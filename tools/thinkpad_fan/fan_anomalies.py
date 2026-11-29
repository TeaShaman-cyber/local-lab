"""Read-only analysis of existing warehouse data; session-local views only."""

import argparse
from pathlib import Path

ACOUSTIC = """
CREATE OR REPLACE TEMP VIEW fan_acoustic_candidates AS
SELECT a.timestamp_ns,a.first_utc_ns,a.second,a.levels_dbfs,a.tones,
    count(p.seq) AS rpm_samples,min(p.tach_rpm) AS matched_min_rpm,
    max(p.tach_rpm) AS matched_max_rpm,max(p.hottest) FILTER (WHERE p.cpu_valid=1) AS max_cpu
FROM acoustic_seconds a LEFT JOIN fan_rpm_candidates p
    ON p.wall_ns>=a.timestamp_ns AND p.wall_ns<a.timestamp_ns+1000000000
WHERE a.schema_version=2 AND (a.levels_dbfs[3]>=-70.6 OR a.levels_dbfs[4]>=-70.9 OR a.levels_dbfs[5]>=-70.0)
GROUP BY ALL
"""
EMPTY = """
CREATE OR REPLACE TEMP VIEW fan_acoustic_candidates AS
SELECT NULL::BIGINT timestamp_ns,NULL::BIGINT first_utc_ns,NULL::INTEGER AS "second",
    NULL::DOUBLE[] levels_dbfs,NULL::DOUBLE[][] tones,0::BIGINT rpm_samples,
    NULL::BIGINT matched_min_rpm,NULL::BIGINT matched_max_rpm,NULL::BIGINT max_cpu
WHERE false
"""


def install(c):
    c.execute(Path(__file__).with_name("fan_anomalies.sql").read_text(encoding="utf-8"))
    available = c.execute(
        "select count(*) from information_schema.tables where table_name='acoustic_seconds'"
    ).fetchone()[0]
    c.execute(ACOUSTIC if available else EMPTY)


def main():
    import duckdb

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args()
    with duckdb.connect(str(args.db), read_only=True) as c:
        install(c)
        print("ELIGIBLE", c.execute("select mode,count(*) from fan_rpm_candidates group by mode").fetchall())
        print(
            "RPM_EPISODES",
            c.execute("select kind,count(*),sum(samples) from fan_rpm_episodes group by kind").fetchall(),
        )
        print(
            "ACOUSTIC_CANDIDATES",
            c.execute("select count(*),count(*) filter(where rpm_samples>0) from fan_acoustic_candidates").fetchone(),
        )


if __name__ == "__main__":
    main()
