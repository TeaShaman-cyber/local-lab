"""Optional, bounded ingestion of immutable acoustic summaries; no microphone or numpy."""

import hashlib
import json
import math
import re

MAX_RECORD = 65536
MAX_NEW = 512
SOURCES = ((1, "acoustic-periodic/records"), (2, "acoustic-high-duty"))
EDGES = {1: [25, 300, 1000, 3500, 8000], 2: [25, 1000, 4000, 8000, 12000, 16000]}
EDGES[3] = EDGES[2]
NS = 1000000000


def integer(v, lo, hi):
    if type(v) is not int or not lo <= v <= hi:
        raise ValueError("integer out of bounds")
    return v


def number(v, lo, hi):
    if type(v) not in (int, float) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError("numeric value out of bounds")
    return float(v)


def parse_peaks(v, version):
    if version != 1:
        return []
    peaks = [
        [
            number(p["frequency_hz"], 25, 8000),
            number(p["level_dbfs"], -400, 100),
            number(p["prominence_db"], -400, 400),
        ]
        for p in v.get("stable_peaks", [])
    ]
    if len(peaks) > 32:
        raise ValueError("too many peaks")
    return peaks


def second_fields(s, version, count, rate):
    if version == 1:
        sec, levels, tones = s["second"], s["median_dbfs"], []
    else:
        sec, levels, tones = s
    limit = (count - 1) // rate if version == 1 else count // rate - 1
    return integer(sec, 0, limit), levels, tones


def normalize_second(levels, tones, edges, version):
    if len(levels) != len(edges) - 1 or not (
        3 <= len(tones) <= 11 if version == 3 else len(tones) == (0 if version == 1 else 3)
    ):
        raise ValueError("invalid band/peak count")
    levels = [number(x, -400, 100) for x in levels]
    low = tones[3:]
    tones = [
        [number(f, lo, hi), number(db, -400, 100), number(pr, -400, 400)]
        for (f, db, pr), (lo, hi) in zip(tones[:3], [(4000, 8000), (8000, 12000), (12000, 16000)], strict=version != 1)
    ]
    if version == 3:
        tones.extend([number(f, 15, 999), number(db, -140, 100), number(pr, 8, 400)] for f, db, pr in low)
    return levels, tones


def parse_seconds(v, version, t, rate, count, edges):
    rows = []
    prev = -1
    seconds = v["band_seconds" if version == 1 else "seconds"]
    if not isinstance(seconds, list) or len(seconds) > 30:
        raise ValueError("invalid seconds")
    for s in seconds:
        sec, levels, tones = second_fields(s, version, count, rate)
        if sec <= prev or (version != 1 and sec != prev + 1):
            raise ValueError("seconds not ordered/contiguous")
        prev = sec
        levels, tones = normalize_second(levels, tones, edges, version)
        rows.append((version, t, sec, t + sec * NS, levels, tones))
    if not rows or (version != 1 and len(rows) != count // rate):
        raise ValueError("incomplete seconds")
    return rows


def parse(path, version):
    with path.open("rb") as f:
        raw = f.read(MAX_RECORD + 1)
    if len(raw) > MAX_RECORD:
        raise ValueError("summary exceeds bound")
    v = json.loads(raw)
    if version == 2 and isinstance(v, dict) and v.get("schema") == 3:
        version = 3
    common = {"schema", "first_utc_ns", "sample_rate", "sample_count", "clock", "capture_quality"}
    allowed = common | (
        {"stable_peaks", "impulses", "band_edges_hz", "band_seconds"}
        if version == 1
        else {"bands_hz", "seconds", "gap_ns"}
    )
    if not isinstance(v, dict) or set(v) - allowed or v.get("schema") != version:
        raise ValueError("unexpected summary fields/schema")
    t = integer(v.get("first_utc_ns"), 1, 2**63 - 31 * NS)
    if path.name != f"trace-{t}.json":
        raise ValueError("filename timestamp mismatch")
    rate = integer(v.get("sample_rate"), 8000 if version == 1 else 32000, 192000)
    count = integer(v.get("sample_count"), rate, 30 * rate)
    edges = EDGES[version]
    if v.get("band_edges_hz" if version == 1 else "bands_hz") != edges:
        raise ValueError("unexpected bands")
    gap = v.get("gap_ns") if version != 1 else None
    if gap is not None:
        integer(gap, -(2**63), 2**63 - 1)
    peaks = parse_peaks(v, version)
    rows = parse_seconds(v, version, t, rate, count, edges)
    return (
        version,
        t,
        hashlib.sha256(raw).hexdigest(),
        rate,
        count,
        gap,
        edges,
        peaks,
        len(raw),
        path.stat().st_mtime_ns,
    ), rows


def init(c):
    c.execute("""create table if not exists acoustic_captures(
        schema_version integer, first_utc_ns bigint, sha256 varchar, sample_rate integer,
        sample_count integer, gap_ns bigint, band_edges_hz integer[], stable_peaks double[][],
        source_bytes integer, source_mtime_ns bigint, primary key(schema_version,first_utc_ns))""")
    c.execute("""create table if not exists acoustic_seconds(
        schema_version integer, first_utc_ns bigint, second integer, timestamp_ns bigint,
        levels_dbfs double[], tones double[][],primary key(schema_version,first_utc_ns,second))""")


def pending_record(path, version, known):
    match = re.fullmatch(r"trace-([0-9]{1,19})\.json", path.name)
    if not match or path.is_symlink():
        raise ValueError("invalid summary path")
    old = known.get((version, int(match[1])))
    stat = path.stat()
    if old and old[1:] == (stat.st_size, stat.st_mtime_ns):
        return None
    record, rows = parse(path, version)
    if old:
        if record[2] != old[0]:
            raise ValueError("conflicting immutable summary")
        return None
    return record, rows


def pending_batches(root, known):
    batches = []
    rejected = 0
    candidates = ((version, path) for version, source in SOURCES
                  for path in sorted((root / source).glob("trace-*.json")))
    for version, path in candidates:
        if len(batches) >= MAX_NEW:
            break
        try:
            batch = pending_record(path, version, known)
        except (ValueError, TypeError, KeyError, OverflowError, OSError) as exc:
            rejected += 1
            if rejected <= 5:
                print("ACOUSTIC_REJECT", path.name, str(exc)[:160], flush=True)
            continue
        if batch is not None:
            batches.append(batch)
    return batches, rejected


def import_optional(c, root):
    if not (root / "acoustic-import.enabled").is_file():
        return 0, 0
    init(c)
    known = {
        (1 if v == 1 else 2, t): (sha, n, m)
        for v, t, sha, n, m in c.execute(
            "select schema_version,first_utc_ns,sha256,source_bytes,source_mtime_ns from acoustic_captures"
        ).fetchall()
    }
    batches, rejected = pending_batches(root, known)
    if batches:
        c.execute("begin")
        try:
            c.executemany("insert into acoustic_captures values (?,?,?,?,?,?,?,?,?,?)", [b[0] for b in batches])
            c.executemany("insert into acoustic_seconds values (?,?,?,?,?,?)", [r for _, rows in batches for r in rows])
            c.execute("commit")
        except Exception:
            c.execute("rollback")
            raise
    print("ACOUSTIC", len(batches), "rejected", rejected, flush=True)
    return len(batches), rejected
