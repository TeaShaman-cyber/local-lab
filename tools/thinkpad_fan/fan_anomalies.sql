-- Version 1: fixed reference, only level 1, no claim about physical cause.
-- A gap or epoch/mode/command transition resets settling.
-- An unusable tach reading breaks an episode, not the known command state.
CREATE OR REPLACE TEMP VIEW fan_rpm_candidates AS
WITH base AS (
 SELECT q.*, w.wall_ns,
   coalesce(q.mode IN (2,3) AND q.level=1 AND q.post_level=1
      AND q.ack=1 AND q.command_ok=1 AND q.post_pending=0
      AND w.wall_ns IS NOT NULL,false) AS eligible
 FROM poll_tach_quality q LEFT JOIN poll_wall_times w USING(run_id,seq)
), lagged AS (
 SELECT *, lag(seq) OVER win AS prev_seq, lag(now) OVER win AS prev_tick,
   lag(wall_ns) OVER win AS prev_wall, lag(epoch) OVER win AS prev_epoch,
   lag(mode) OVER win AS prev_mode, lag(eligible) OVER win AS prev_eligible
 FROM base WINDOW win AS (PARTITION BY run_id ORDER BY seq)
), breaks AS (
 SELECT *, CASE WHEN eligible AND prev_eligible AND seq=prev_seq+1
   AND epoch=prev_epoch AND mode=prev_mode
   AND now-prev_tick BETWEEN 1 AND 2000
   AND wall_ns-prev_wall BETWEEN 0 AND 3000000000 THEN 0 ELSE 1 END AS boundary
 FROM lagged
), runs AS (
 SELECT *, sum(boundary) OVER (PARTITION BY run_id ORDER BY seq ROWS UNBOUNDED PRECEDING) AS segment
 FROM breaks
), settled AS (
 SELECT *, now-min(now) OVER (PARTITION BY run_id,segment) AS stable_ms
 FROM runs
)
SELECT run_id,seq,wall_ns,now,epoch,mode,level,segment,tach_rpm,cpu_valid,package,hottest,
 CASE WHEN tach_rpm<2100 THEN 'low' WHEN tach_rpm>3300 THEN 'high' END AS kind
FROM settled WHERE eligible AND tach_quality='dual' AND stable_ms>=10000;

CREATE OR REPLACE TEMP VIEW fan_rpm_episodes AS
WITH ordered AS (
 SELECT *, CASE WHEN lag(kind) OVER win=kind AND lag(seq) OVER win=seq-1 THEN 0 ELSE 1 END AS boundary
 FROM fan_rpm_candidates WINDOW win AS (PARTITION BY run_id,segment ORDER BY seq)
), grouped AS (
 SELECT *,sum(boundary) OVER (PARTITION BY run_id,segment ORDER BY seq ROWS UNBOUNDED PRECEDING) AS episode
 FROM ordered
)
SELECT run_id,segment,episode,mode,level,kind,min(wall_ns) AS first_ns,max(wall_ns) AS last_ns,
 count(*) AS samples,min(tach_rpm) AS min_rpm,max(tach_rpm) AS max_rpm,
 max(hottest) FILTER (WHERE cpu_valid=1) AS max_cpu,
 max(now)-min(now) AS observed_span_ms
FROM grouped WHERE kind IS NOT NULL
GROUP BY run_id,segment,episode,mode,level,kind;
