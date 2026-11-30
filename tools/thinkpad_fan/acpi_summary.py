"""Bounded, payload-free ACPI summaries for either local hardware warehouse."""
import argparse
import json
from pathlib import Path

PROVIDER = "c514638f-7723-485b-bcfc-96565d735d4a"
# ACPI NameSeg syntax only; never export arbitrary strings from event payloads.
NAME_PATTERN = r"\\?[A-Z_][A-Z0-9_]{0,3}(\.[A-Z_][A-Z0-9_]{0,3})*"
COUNTS_SQL = """
WITH decoded AS (
    SELECT sha,event_id,version,
      json_extract_string(event,'$.properties.AmlMethodName') AS name,
      try_cast(json_extract_string(event,'$.properties.AmlMethodState') AS BIGINT) AS state,
      try_cast(json_extract_string(event,'$.properties.GpeRegister') AS BIGINT) AS reg,
      try_cast(json_extract_string(event,'$.properties.UnexpectedEventMap') AS BIGINT) AS mask
    FROM events
    WHERE sha IN (SELECT unnest(?)) AND lower(trim(provider_id,'{}'))=?
), typed AS (
    SELECT sha,CASE
      WHEN version=0 AND (event_id=23 OR (event_id=7 AND state IN (0,1)))
       AND length(name)<=128 AND regexp_full_match(name,?) THEN 'method'
      WHEN version=0 AND event_id=2 AND reg BETWEEN 0 AND 255
       AND mask BETWEEN 0 AND 4294967295 THEN 'gpe'
      ELSE 'other' END AS kind,
      event_id,name,state,reg,mask
    FROM decoded
)
SELECT sha,kind,CASE WHEN kind='method' THEN name END AS name,
    CASE WHEN kind='gpe' THEN reg END AS reg,
    CASE WHEN kind='gpe' THEN mask END AS mask,
    count(*) AS records,
    count_if(event_id=7 AND state=1) AS starts,
    count_if(event_id=7 AND state=0) AS ends,
    count_if(event_id=23) AS frequency_records
FROM typed GROUP BY 1,2,3,4,5 ORDER BY 1,2,3,4,5
"""


def summarize(c, limit=10):
    if type(limit) is not int or not 1 <= limit <= 64:
        raise ValueError("limit must be an integer from 1 to 64")
    captures = {}
    for sha, start, end, lost, buffers, mode in c.execute(
        """SELECT sha,started_ns,ended_ns,events_lost,buffers_lost,mode
           FROM capture_batches ORDER BY started_ns DESC NULLS LAST,sha LIMIT ?""",
        [limit],
    ).fetchall():
        captures[sha] = {
            "sha": sha, "started_ns": start, "ended_ns": end,
            "duration_ns": end-start if start is not None and end is not None and end>start else None,
            "events_lost": lost, "buffers_lost": buffers, "mode": mode,
            "provider_records": 0, "unclassified_records": 0,
            "methods": [], "unexpected_gpe": [],
        }
    if captures:
        for sha, kind, name, reg, mask, n, starts, ends, freq in c.execute(
            COUNTS_SQL, [list(captures), PROVIDER, NAME_PATTERN]
        ).fetchall():
            row = captures[sha]
            row["provider_records"] += n
            if kind == "method":
                row["methods"].append({"name": name, "starts": starts,
                                       "ends": ends, "frequency_records": freq})
            elif kind == "gpe":
                row["unexpected_gpe"].append({"register": reg, "mask": mask, "records": n})
            else:
                row["unclassified_records"] += n
    return {"schema": 1, "captures": list(captures.values())}


def main():
    import duckdb

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("database", type=Path)
    p.add_argument("--limit", type=int, default=10)
    args = p.parse_args()
    with duckdb.connect(str(args.database), read_only=True) as c:
        c.execute("set threads=2")
        c.execute("begin")
        report = summarize(c, args.limit)
        c.execute("commit")
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    main()
