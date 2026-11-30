"""Real DuckDB, synthetic observations; no hardware or persistent DB writes."""

import duckdb
import pytest
from fan_anomalies import install


@pytest.fixture
def db():
    with duckdb.connect() as c:
        c.execute("""create table poll_tach_quality(run_id varchar,seq bigint,mode int,level int,
            post_level int,ack int,command_ok int,post_pending int,epoch int,now bigint,
            tach_quality varchar,tach_rpm int,cpu_valid int,package int,hottest int)""")
        c.execute("create table poll_wall_times(run_id varchar,seq bigint,wall_ns bigint)")
        yield c


def add(c, seq, rpm, *, mode=3, level=1, quality="dual", epoch=0, tick=None, pending=0, post=None):
    c.execute(
        "insert into poll_tach_quality values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            "r",
            seq,
            mode,
            level,
            level if post is None else post,
            1,
            1,
            pending,
            epoch,
            seq * 1000 if tick is None else tick,
            quality,
            rpm,
            1,
            68,
            69,
        ],
    )
    c.execute("insert into poll_wall_times values (?,?,?)", ["r", seq, 1700000000000000000 + seq * 1000000000])


def test_incident_and_recovery(db):
    for i in range(1, 16):
        add(db, i, 2524)
    for i, rpm in enumerate([1479, 1001, 1923, 4464, 2493, 2524], 16):
        add(db, i, rpm)
    install(db)
    assert db.execute("select kind,samples,min_rpm,max_rpm from fan_rpm_episodes order by first_ns").fetchall() == [
        ("low", 3, 1001, 1923),
        ("high", 1, 4464, 4464),
    ]


def test_unknown_breaks_episode_and_command_transition_excluded(db):
    for i in range(1, 16):
        add(db, i, 2524)
    add(db, 16, 1001)
    add(db, 17, None, quality="unknown")
    add(db, 18, 1100)
    add(db, 19, 4400, pending=1)
    add(db, 20, 4400, post=2)
    add(db, 21, 4400, level=2)
    add(db, 22, 4400)
    install(db)
    assert db.execute("select kind,samples from fan_rpm_episodes order by first_ns").fetchall() == [
        ("low", 1),
        ("low", 1),
    ]


def test_resume_and_gap_require_settling(db):
    for i in range(1, 16):
        add(db, i, 2524)
    add(db, 16, 1000, epoch=1)
    add(db, 18, 1000, epoch=1)
    add(db, 19, 1000, epoch=1, tick=25000)
    install(db)
    assert db.execute("select count(*) from fan_rpm_episodes").fetchone() == (0,)


def test_optional_acoustic_and_no_match_remain_unknown(db):
    install(db)
    assert db.execute("select count(*) from fan_acoustic_candidates").fetchone() == (0,)
    db.execute(
        "create table acoustic_seconds(schema_version int,first_utc_ns bigint,second int,timestamp_ns bigint,levels_dbfs double[],tones double[][])"
    )
    for i in range(1, 16):
        add(db, i, 2524)
    t = 1700000015000000000
    db.execute(
        "insert into acoustic_seconds values (3,?,0,?,[-60,-81,-65,-64,-82],[[5000,-80,20],[9574,-75,25],[14000,-90,8],[42,-65,15]])",
        [t, t],
    )
    db.execute("insert into acoustic_seconds values (1,?,0,?,[-40,-40,-40,-40],[])", [t, t])
    db.execute(
        "insert into acoustic_seconds values (2,?,0,?,[-60,-81,-83,-83,-82],[[5000,-90,20],[9574,-95,25],[14000,-90,8]])",
        [t + 1000000000, t + 1000000000],
    )
    install(db)
    assert db.execute("select timestamp_ns,rpm_samples,matched_min_rpm from fan_acoustic_candidates").fetchall() == [
        (t, 1, 2524)
    ]


def test_power_context_does_not_treat_missing_as_false(db):
    for i in range(1, 16):
        add(db, i, 2524)
    add(db, 16, 1001)
    add(db, 17, 2524)
    add(db, 18, 4464)
    install(db)
    assert db.execute("select power_samples, any_prochot from fan_episode_power order by first_ns").fetchall() == [
        (0, None),
        (0, None),
    ]
    db.execute("""create table cpu_limit_samples(start_ns bigint,end_ns bigint,pl1_w double,pl2_w double,
        pl1_active boolean,pl2_active boolean,thermal_active boolean,prochot_active boolean)""")
    t = 1700000018000000000
    db.execute("insert into cpu_limit_samples values (?,?,51,51,true,false,false,false)", [t - 100, t + 100])
    install(db)
    assert db.execute("select power_samples,any_prochot from fan_episode_power order by first_ns").fetchall() == [
        (0, None),
        (1, False),
    ]


def test_fractional_acoustic_timestamp_matches_recorded_second(db):
    for i in range(1, 16):
        add(db, i, 2524)
    add(db, 16, 1001)
    add(db, 17, 4464)
    db.execute(
        "create table acoustic_seconds(schema_version int,first_utc_ns bigint,second int,timestamp_ns bigint,levels_dbfs double[],tones double[][])"
    )
    t = 1700000016250000000
    db.execute("insert into acoustic_seconds values (2,?,0,?,[-60,-81,-65,-64,-82],[])", [t, t])
    install(db)
    assert db.execute("select rpm_samples,matched_min_rpm from fan_acoustic_candidates").fetchone() == (1, 1001)


def test_power_overlaps_final_recorded_second(db):
    for i in range(1, 16):
        add(db, i, 2524)
    add(db, 16, 1001)
    db.execute("""create table cpu_limit_samples(start_ns bigint,end_ns bigint,pl1_w double,pl2_w double,
        pl1_active boolean,pl2_active boolean,thermal_active boolean,prochot_active boolean)""")
    t = 1700000016000000000
    db.execute("insert into cpu_limit_samples values (?,?,51,51,true,false,false,true)", [t + 500000000, t + 600000000])
    db.execute(
        "insert into cpu_limit_samples values (?,?,51,51,true,false,false,false)", [t + 1000000000, t + 1100000000]
    )
    install(db)
    assert db.execute("select power_samples,any_prochot from fan_episode_power").fetchone() == (1, True)


def test_cli_distinguishes_coverage_and_exposes_power(db):
    from fan_anomalies import report

    install(db)
    assert report(db)["acoustic"]["observed_seconds"] == 0
    db.execute(
        "create table acoustic_seconds(schema_version int,first_utc_ns bigint,second int,timestamp_ns bigint,levels_dbfs double[],tones double[][])"
    )
    t = 1700000015000000000
    db.execute("insert into acoustic_seconds values (2,?,0,?,[-60,-81,-83,-83,-82],[])", [t, t])
    for i in range(1, 16):
        add(db, i, 2524)
    add(db, 16, 1001)
    install(db)
    r = report(db)
    assert r["acoustic"] == {"observed_seconds": 1, "candidates": 0, "matched_candidates": 0}
    assert len(r["power"]) == 1 and r["power"][0]["power_samples"] == 0 and r["power"][0]["any_prochot"] is None
