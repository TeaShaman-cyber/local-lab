#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../../.."
out="$(realpath -m "${1:?absolute output directory required}")"
: "${CRAPPER_SOURCE:?pinned crapper checkout required}"
test "$(git -C "$CRAPPER_SOURCE" rev-parse HEAD)" = fdd0c01387e4211c74b23c2cdd11c06d90883838
test -z "$(git -C "$CRAPPER_SOURCE" status --porcelain --untracked-files=no)"
test -z "$(git status --porcelain --untracked-files=no)"
mkdir -p "$out"
test -z "$(ls -A "$out")"
export PYTHONPATH="$CRAPPER_SOURCE/src"
export COVERAGE_RCFILE="$out/coverage.ini"
cat > "$COVERAGE_RCFILE" <<CFG
[run]
branch = True
source = tools/thinkpad_fan
relative_files = True
patch = subprocess
parallel = True
data_file = $out/.coverage
omit = */test_*.py,*/crap/*
CFG
python -m pytest tools/thinkpad_fan/crap/test_report.py -q
python -m coverage run -m pytest tools/thinkpad_fan -q
python -m coverage combine
python -m coverage lcov -o "$out/python.lcov"
python -m coverage json -o "$out/python.json"
python tools/thinkpad_fan/crap/report.py --lcov "$out/python.lcov" --output "$out/report.json" | tee "$out/summary.txt"
test -z "$(git status --porcelain --untracked-files=no)"
