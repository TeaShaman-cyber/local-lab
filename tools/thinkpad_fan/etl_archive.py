"""Bounded reversible ETL representation; SHA is always of original bytes."""
import argparse
import gzip
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

MAX_RAW = 32 * 1024**2
RAW = "hardware.etl"
PACKED = RAW + ".gz"


def read_bounded(path, *, compressed=False):
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid ETL file")
    if path.stat().st_size > MAX_RAW + (65536 if compressed else 0):
        raise ValueError("trace exceeds input bound")
    opener = gzip.open if compressed else open
    with opener(path, "rb") as f:
        data = f.read(MAX_RAW+1)
    if len(data) > MAX_RAW:
        raise ValueError("trace exceeds input bound")
    return data


def read_trace(folder):
    plain, packed = folder/RAW, folder/PACKED
    if plain.exists():
        data = read_bounded(plain)
        if packed.exists() and read_bounded(packed, compressed=True) != data:
            raise ValueError("conflicting ETL representations")
        return data
    return read_bounded(packed, compressed=True)


def identity(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def decoder_path(folder, expected_sha):
    data = read_trace(folder)
    if identity(data) != expected_sha:
        raise ValueError("ETL identity mismatch")
    plain = folder/RAW
    if plain.exists():
        yield plain
        if read_trace(folder) != data:
            raise ValueError("trace changed during decode")
    else:
        with tempfile.TemporaryDirectory(prefix="etl-decode-") as directory:
            path = Path(directory)/RAW
            path.write_bytes(data)
            yield path


def publish(path, data, original, *, compressed=False):
    """Same-directory atomic publication, verify bytes before and after rename."""
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".etl-", delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        if read_bounded(temp, compressed=compressed) != original:
            raise ValueError("ETL representation verification failed")
        os.replace(temp, path)
        if read_bounded(path, compressed=compressed) != original:
            raise ValueError("ETL published verification failed")
    finally:
        temp.unlink(missing_ok=True)


def pack_trace(folder, expected_sha, expected_bytes, *, replace=False):
    if not (folder/"anchors.json").is_file():
        raise ValueError("completed capture required")
    plain, packed = folder/RAW, folder/PACKED
    raw = read_trace(folder)
    if identity(raw) != expected_sha or len(raw) != expected_bytes:
        raise ValueError("ETL receipt mismatch")
    if not plain.exists():
        return packed.stat().st_size
    if not packed.exists():
        encoded = gzip.compress(raw, compresslevel=6, mtime=0)
        if len(encoded) >= len(raw):
            return len(raw)
        publish(packed, encoded, raw, compressed=True)
    if replace:
        if read_bounded(plain) != raw or read_bounded(packed, compressed=True) != raw:
            raise ValueError("ETL changed before replacement")
        plain.unlink()
    return packed.stat().st_size


def restore_trace(folder, expected_sha, *, replace=True):
    raw = read_trace(folder)
    if identity(raw) != expected_sha:
        raise ValueError("ETL receipt mismatch")
    plain, packed = folder/RAW, folder/PACKED
    if not plain.exists():
        publish(plain, raw, raw)
    if replace and packed.exists():
        if read_bounded(packed, compressed=True) != read_bounded(plain):
            raise ValueError("ETL changed before restoration")
        packed.unlink()
    return len(raw)


def committed_receipts():
    from cpu_pg import psql

    rows = json.loads(psql("telemetry_reader",sql="""SELECT coalesce(json_agg(json_build_array(sha,bytes)),'[]'::json)
        FROM (SELECT sha,bytes FROM telemetry.imports UNION SELECT sha,bytes FROM telemetry.etl_archive) q"""))
    result = {}
    for sha, size in rows:
        if sha in result and result[sha] != size:
            raise ValueError("conflicting committed ETL receipts")
        result[sha] = size
    return result


def pack_completed(root, receipts, limit, *, replace=False):
    if type(limit) is not int or not 1 <= limit <= 64:
        raise ValueError("limit must be 1..64")
    count = before = after = 0
    for folder in sorted((root/"etl").glob("segment-*")):
        if count >= limit:
            break
        if not (folder/"anchors.json").is_file() or not (folder/RAW).is_file():
            continue
        data = read_trace(folder)
        sha, size = identity(data), len(data)
        if receipts.get(sha) != size:
            continue
        packed = pack_trace(folder, sha, size, replace=replace)
        count += 1
        before += size
        after += packed
    return {"count":count,"original_bytes":before,"packed_bytes":after,"replace":replace}


def main():
    from hardware_warehouse import ROOT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit",type=int,choices=range(1,65),default=12)
    parser.add_argument("--replace-verified",action="store_true",help="Replace originals only after verification; requires exclusive maintenance window")
    args = parser.parse_args()
    print(json.dumps(pack_completed(ROOT, committed_receipts(),args.limit,replace=args.replace_verified)))


if __name__=="__main__":
    main()
