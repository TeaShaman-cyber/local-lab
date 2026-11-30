"""Read-only analysis of existing warehouse data; session-local views only."""

import argparse
import json
from pathlib import Path

ACOUSTIC = """
CREATE OR REPLACE TEMP VIEW fan_acoustic_candidates AS
SELECT a.timestamp_ns,a.first_utc_ns,a.second,a.levels_dbfs,a.tones,
    count(p.seq) AS rpm_samples,min(p.tach_rpm) AS matched_min_rpm,
    max(p.tach_rpm) AS matched_max_rpm,max(p.hottest) FILTER (WHERE p.cpu_valid=1) AS max_cpu
FROM acoustic_seconds a LEFT JOIN fan_rpm_candidates p
    ON p.wall_ns // 1000000000 = a.timestamp_ns // 1000000000
WHERE a.schema_version in (2,3) AND (a.levels_dbfs[3]>=-70.6 OR a.levels_dbfs[4]>=-70.9 OR a.levels_dbfs[5]>=-70.0)
GROUP BY ALL
"""
EMPTY = """
CREATE OR REPLACE TEMP VIEW fan_acoustic_candidates AS
SELECT NULL::BIGINT timestamp_ns,NULL::BIGINT first_utc_ns,NULL::INTEGER AS "second",
    NULL::DOUBLE[] levels_dbfs,NULL::DOUBLE[][] tones,0::BIGINT rpm_samples,
    NULL::BIGINT matched_min_rpm,NULL::BIGINT matched_max_rpm,NULL::BIGINT max_cpu
WHERE false
"""


POWER = """
CREATE OR REPLACE TEMP VIEW fan_episode_power AS
SELECT e.*, count(p.start_ns) AS power_samples,
    min(p.pl1_w) AS min_pl1_w,max(p.pl1_w) AS max_pl1_w,
    min(p.pl2_w) AS min_pl2_w,max(p.pl2_w) AS max_pl2_w,
    bool_or(p.pl1_active) AS any_pl1,bool_or(p.pl2_active) AS any_pl2,
    bool_or(p.thermal_active) AS any_thermal,bool_or(p.prochot_active) AS any_prochot
FROM fan_rpm_episodes e LEFT JOIN cpu_limit_samples p
    ON p.start_ns<e.last_ns+1000000000 AND p.end_ns>=e.first_ns
GROUP BY ALL
"""
NO_POWER = """
CREATE OR REPLACE TEMP VIEW fan_episode_power AS
SELECT e.*,0::BIGINT power_samples,NULL::DOUBLE min_pl1_w,NULL::DOUBLE max_pl1_w,
    NULL::DOUBLE min_pl2_w,NULL::DOUBLE max_pl2_w,NULL::BOOLEAN any_pl1,
    NULL::BOOLEAN any_pl2,NULL::BOOLEAN any_thermal,NULL::BOOLEAN any_prochot
FROM fan_rpm_episodes e
"""


def install(c):
    c.execute(Path(__file__).with_name("fan_anomalies.sql").read_text(encoding="utf-8"))
    available = c.execute(
        "select count(*) from information_schema.tables where table_name='acoustic_seconds'"
    ).fetchone()[0]
    c.execute(ACOUSTIC if available else EMPTY)
    coverage = (
        "SELECT count(*) AS observed_seconds FROM acoustic_seconds WHERE schema_version in (2,3)"
        if available
        else "SELECT 0::BIGINT AS observed_seconds"
    )
    c.execute("CREATE OR REPLACE TEMP VIEW fan_acoustic_coverage AS " + coverage)
    power = c.execute("select count(*) from information_schema.tables where table_name='cpu_limit_samples'").fetchone()[
        0
    ]
    c.execute(POWER if power else NO_POWER)


def report(c):
    observed = c.execute("select observed_seconds from fan_acoustic_coverage").fetchone()[0]
    candidates, matched = c.execute(
        "select count(*),count(*) filter(where rpm_samples>0) from fan_acoustic_candidates"
    ).fetchone()
    cur = c.execute("select * from fan_episode_power order by first_ns,run_id,segment,episode")
    names = [col[0] for col in cur.description]
    power = [dict(zip(names, row)) for row in cur.fetchall()]
    return {
        "eligible": c.execute("select mode,count(*) from fan_rpm_candidates group by mode order by mode").fetchall(),
        "rpm_episodes": c.execute(
            "select mode,kind,count(*),sum(samples) from fan_rpm_episodes group by mode,kind order by mode,kind"
        ).fetchall(),
        "acoustic": {"observed_seconds": observed, "candidates": candidates, "matched_candidates": matched},
        "power": power,
    }


def main():
    import duckdb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    with duckdb.connect(str(args.db), read_only=True) as c:
        install(c)
        print(json.dumps(report(c), allow_nan=False))


if __name__ == "__main__":
    main()
