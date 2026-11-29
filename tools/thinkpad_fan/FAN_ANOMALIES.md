# Fan anomaly detector v1 (#289)

Read-only, on demand, with connection-local TEMP VIEWs. No warehouse schema
migration, task, hardware access, or persistent writer. Run:

    python tools/thinkpad_fan/fan_anomalies.py --db D:/theseus-hardware/hardware.duckdb

If a writer owns the DB, retry when it closes; do not interrupt collection.

Reference: operator reported quiet normal operation at local 2026-11-29 13:01:03.
Candidate preceding minute had 52 polls, 32 dual, median 2524 RPM, 19 recorded
acoustic seconds; exact quiet onset unknown. V1 thresholds are provisional and
frozen for the old/new fan comparison, not learned from the future dataset.
RPM: level 1 only, Smart and Manual separately, <2100 or >3300 RPM, dual
qualification from hardware_quality.sql, at least 10 s same command state.
Reset settling on sequence gaps, epoch/mode/command changes, invalid ack,
pending command, tick gap >2s or wall gap >3s. Unknown/single tach breaks an
episode but does not reset an otherwise observed command state. A single
sample is a candidate, not physical proof. Episode observed span is a lower
bound, never interpolate across a gap. Rates use eligible observed samples,
not elapsed hours without evidence.

Acoustic: schema2 only; 4–8, 8–12, 12–16 kHz maximum-window bands at least
12 dB above the respective quiet-reference medians (-82.6,-82.9,-82.0).
Candidates may be non-fan sounds. No acoustic sample means unknown, not quiet.
Same recorded-second bucket join uses integer Unix-second division; it is coarse wall-time evidence, not exact physical overlap. Unmatched remains NULL.
Power context joins CPU limit acquisition intervals overlapping the episode recorded-second buckets, including its final second; no overlap
means zero samples and NULL flags, not no throttling. Neither limits nor
thermal flags measure fan supply voltage/current. The old capture schema is
not comparable; no retrospective classification of unrecorded sound.

Views: fan_rpm_candidates (eligible rows including normal), fan_rpm_episodes,
fan_acoustic_candidates, fan_episode_power. Use identical thresholds before
and after fan replacement, separate mode/level and hardware identity/time
windows; censor transitions, report observed coverage and raw quality.
No claim of a causal mechanism or a validated acoustic classifier.

The CLI emits JSON with eligible samples by mode, RPM episodes by mode/kind,
observed schema-2 acoustic seconds, candidates and matches, and individual
episode power context. Zero observed seconds means unknown, not quiet.
