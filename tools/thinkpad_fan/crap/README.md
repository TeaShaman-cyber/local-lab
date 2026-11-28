# Advisory change-risk report (#289)

Same branch-first / line-fallback CRAP proxy as Observatory #55, with pinned
crapper complexity parser. Original metric uses basis-path coverage; this is
not an exact basis-path measure. Unknown is not zero. High scores are review
priorities, not a defect count. No threshold or branch protection changes.
Scope: tracked top-level production Python modules under tools/thinkpad_fan,
excluding tests and measurement tools. Native Windows adapters are not executed
by Linux fixtures; zeros mean no observed hits in this suite only. C++ TPFan is
a separate measurement problem. No production hardware or credentials needed.

Run with Python 3.11, requirements.txt installed in an isolated environment,
and CRAPPER_SOURCE pointing to the clean exact commit in run.sh:
`bash tools/thinkpad_fan/crap/run.sh /absolute/new-empty-output-dir`.
CI publishes exact source SHA, coverage numerators/denominators, LCOV and JSON.
Parser and score logic adapted from Observatory experiments/crap/report.py.
