"""Advisory Python CRAP proxy using exact-path LCOV and pinned crapper complexity."""

import argparse
import hashlib
import importlib.metadata
import json
import subprocess
from pathlib import Path, PurePosixPath, PureWindowsPath


def read_lcov(text):
    files = {}
    path = None
    for line in text.splitlines():
        if line.startswith("SF:"):
            path = line[3:].replace("\\", "/")
            if (not path or path in files or PureWindowsPath(path).drive
                    or path.startswith("/") or ".." in PurePosixPath(path).parts):
                raise ValueError("duplicate or nonrelative source path")
            files[path] = {"line": {}, "branch": {}}
        elif line == "end_of_record":
            path = None
        elif line.startswith(("DA:", "BRDA:")):
            if path is None:
                raise ValueError("coverage record outside source")
            parts = line.split(":", 1)[1].split(",")
            if line.startswith("DA:"):
                key = int(parts[0])
                hits = int(parts[1])
                kind = "line"
            else:
                key = (int(parts[0]), parts[1], parts[2])
                hits = 0 if parts[3] == "-" else int(parts[3])
                kind = "branch"
            records = files[path][kind]
            if key in records or hits < 0:
                raise ValueError("duplicate or invalid coverage record")
            records[key] = hits
    return files


def score(cc, start, end, coverage):
    if coverage is not None:
        for kind in ("branch", "line"):
            values = [
                v
                for k, v in coverage[kind].items()
                if start <= (k[0] if kind == "branch" else k) <= end
            ]
            if values:
                covered = sum(v > 0 for v in values)
                total = len(values)
                return covered, total, kind, cc**2 * (1 - covered / total) ** 3 + cc
    return 0, 0, "unknown", None


def source_paths(root):
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=root).decode().split("\x00")
    return sorted(path for path in paths
                  if PurePosixPath(path).parent == PurePosixPath("tools/thinkpad_fan")
                  and PurePosixPath(path).suffix == ".py"
                  and not PurePosixPath(path).name.startswith("test_"))


def report(root, lcov):
    from crapper.languages import functions_in_file

    coverage = read_lcov(lcov.read_text())
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    entries = []
    sources = source_paths(root)
    if set(coverage) != set(sources):
        raise ValueError("LCOV source scope mismatch")
    for path in sources:
        p = Path(path)
        for f in functions_in_file("python", (root / p).read_text(), path, str(root)):
            hit, total, kind, risk = score(f.complexity, f.start_line, f.end_line, coverage.get(path))
            entries.append(dict(path=path, name=f.name, start=f.start_line, end=f.end_line,
                                cc=f.complexity, covered=hit, opportunities=total,
                                coverage_kind=kind, crap=risk))
    if not entries or not any(r["crap"] is not None for r in entries):
        raise ValueError("no attributable coverage")
    entries.sort(key=lambda r: (r["crap"] is None, -(r["crap"] or 0), r["path"], r["start"]))
    return dict(source_sha=sha, scope=sources, threshold_advisory=30, entries=entries,
                analyzer_source="fdd0c01387e4211c74b23c2cdd11c06d90883838",
                versions={n: importlib.metadata.version(n) for n in
                          ("coverage", "tree-sitter", "tree-sitter-language-pack")},
                coverage_sha256=hashlib.sha256(lcov.read_bytes()).hexdigest())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--lcov", type=Path)
    p.add_argument("--scope", action="store_true")
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    if a.scope:
        print("\n".join(source_paths(a.root.resolve())))
        return
    if a.lcov is None or a.output is None:
        p.error("--lcov and --output required")
    r = report(a.root.resolve(), a.lcov)
    a.output.write_text(json.dumps(r, indent=2) + "\n")
    entries = r["entries"]
    print("Advisory CRAP proxy, source", r["source_sha"])
    print("Functions", len(entries), "UNKNOWN", sum(e["crap"] is None for e in entries),
          "CRAP >30", sum((e["crap"] or 0) > 30 for e in entries))
    for e in entries[:20]:
        print(e["path"], e["name"], e["cc"], e["coverage_kind"],
              f'{e["covered"]}/{e["opportunities"]}', e["crap"])


if __name__ == "__main__":
    main()
