#!/usr/bin/env python3
"""Reproducible LLVM coverage + function-level advisory CRAP for this crate."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def measured_lines(lcov):
    result = {}
    current = None
    for line in lcov.splitlines():
        if line.startswith("SF:"):
            current = Path(line[3:]).resolve().relative_to(ROOT).as_posix()
            result.setdefault(current, {})
        elif line.startswith("DA:"):
            if current is None:
                raise ValueError("DA outside source record")
            number, count, *_ = line[3:].split(",")
            number, count = int(number), int(count)
            result[current][number] = result[current].get(number, 0) + count
        elif line == "end_of_record":
            current = None
    return result


def function_rows(node, source, lines):
    if node["kind"] == "function":
        start, end = node["start_line"], node["end_line"]
        cc = node["metrics"]["cyclomatic"]["sum"]
        hits = [v for n, v in lines.items() if start <= n <= end]
        ratio = sum(v > 0 for v in hits) / len(hits) if hits else None
        yield {
            "source": source, "name": node["name"], "start": start, "end": end,
            "cyclomatic": cc, "lines": len(hits), "covered_lines": sum(v > 0 for v in hits),
            "crap_line_proxy": round(cc + cc**2 * (1 - ratio)**3, 4)
            if ratio is not None else None,
        }
    for child in node.get("spaces", []):
        yield from function_rows(child, source, lines)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: coverage.py OUTPUT_DIR (outside crate)")
    out = Path(sys.argv[1]).resolve()
    if ROOT == out or ROOT in out.parents:
        raise SystemExit("output must be outside crate")
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit("output directory must be empty")
    cov = os.environ.get("LLVM_COV", "llvm-cov-17")
    prof = os.environ.get("LLVM_PROFDATA", "llvm-profdata-17")
    rca = os.environ["RUST_CODE_ANALYSIS"]
    sources = sorted(p.relative_to(ROOT).as_posix() for part in ("src", "examples")
                     for p in (ROOT / part).rglob("*.rs"))
    if not sources:
        raise SystemExit("no measured sources")
    with tempfile.TemporaryDirectory(prefix="thermal-cov-") as tmp:
        work = Path(tmp)
        env = dict(os.environ, LLVM_PROFILE_FILE=str(work / "%m-%p.profraw"),
                   RUSTFLAGS="-C instrument-coverage", CARGO_TARGET_DIR=str(work / "target"))
        build = run(["cargo", "test", "--locked", "--offline", "--all-targets",
                     "--message-format=json"], env=env, stdout=subprocess.PIPE, text=True)
        artifacts = [json.loads(line) for line in build.stdout.splitlines()
                     if line.startswith("{")]
        objects = sorted({a["executable"] for a in artifacts
                          if a.get("reason") == "compiler-artifact" and a.get("executable")})
        # Exercise the real CLI, not merely its empty Rust test harness.
        run(["cargo", "build", "--locked", "--offline", "--example", "replay"], env=env)
        executable = work / "target" / "debug" / "examples" / "replay"
        sample = ("1 pre_ready:0:0 command_ibf_clear:1:8 address_ibf_clear:2:0 "
                  "obf_wait:3:1 data_read:4:72 post_clear:5:0\ninvalid\n")
        expected = "Candidate { raw: 72 }\nUnknown(Malformed)\n"
        result = run([str(executable)], env=env, input=sample, text=True, stdout=subprocess.PIPE)
        if result.stdout != expected:
            raise RuntimeError("replay CLI output mismatch")
        objects.append(str(executable))
        profiles = sorted(str(p) for p in work.glob("*.profraw"))
        if not objects or not profiles:
            raise RuntimeError("missing executed binaries/profiles")
        run([prof, "merge", "-sparse", *profiles, "-o", str(work / "merged.profdata")])
        base = [objects[0], "-instr-profile=" + str(work / "merged.profdata"),
                *["-object=" + p for p in objects[1:]], *sources]
        for filename, command in (("coverage.json", ["export"]), ("coverage.lcov", ["export", "--format=lcov"]),
                                  ("coverage.txt", ["report"])):
            with (out / filename).open("wb") as stream:
                run([cov, *command, *base], stdout=stream)
    lines = measured_lines((out / "coverage.lcov").read_text())
    if set(lines) != set(sources):
        raise RuntimeError(f"coverage scope mismatch: {sorted(lines)} != {sources}")
    metrics = out / "complexity"
    metrics.mkdir()
    for source in sources:
        run([rca, "-m", "-p", source, "-O", "json", "-o", str(metrics)])
    rows = []
    for source in sources:
        node = json.loads((metrics / (source + ".json")).read_text())
        rows.extend(function_rows(node, source, lines[source]))
    if not rows:
        raise RuntimeError("no function metrics")
    report = {
        "source_sha": run(["git", "rev-parse", "HEAD"], stdout=subprocess.PIPE, text=True).stdout.strip(),
        "working_tree_dirty": bool(run(["git", "status", "--porcelain", "--", "."],
                                      stdout=subprocess.PIPE, text=True).stdout.strip()),
        "scope": sources, "metric": "CRAP proxy using LLVM executable source-line coverage and RCA cyclomatic complexity",
        "functions": rows,
    }
    (out / "crap.json").write_text(json.dumps(report, indent=2) + "\n")
    print((out / "coverage.txt").read_text())
    for row in sorted(rows, key=lambda r: r["crap_line_proxy"] or -1, reverse=True)[:10]:
        print(row)
    print("Unmeasured functions:", sum(r["crap_line_proxy"] is None for r in rows))


if __name__ == "__main__":
    main()
