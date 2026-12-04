import sqlite3

import pytest
from esif_store import connect, record


def frame():
    return {"start_ms": 1000, "end_ms": 1030, "esif": [62, 43, 48, 45, 0, 66, 62, 62],
            "thm0_dk": 3352, "esif_status": "ok", "thm0_status": "ok"}


def test_read_during_write(tmp_path):
    p = tmp_path / "observations.sqlite"
    with connect(p) as writer:
        record(writer, "a", 0, frame())
    reader = sqlite3.connect(p)
    try:
        with connect(p) as writer:
            record(writer, "a", 1, frame())
            assert reader.execute("select count(*) from observations").fetchone()[0] == 1
        assert reader.execute("select count(*) from observations").fetchone()[0] == 2
    finally:
        reader.close()


def test_preserve_missing_and_raw_zero(tmp_path):
    with connect(tmp_path / "observations.sqlite") as db:
        record(db, "a", 0, frame())
        record(db, "a", 1, dict(frame(), esif=None, esif_status="unavailable"))
        assert db.execute("select d4, esif_status from observations order by seq").fetchall() == [
            (0, "ok"), (None, "unavailable")]
        assert db.execute("select count(*) from observations where source_time_ms is not null").fetchone()[0] == 0


@pytest.mark.parametrize("changes", [{"end_ms": 999}, {"esif": [1, 2]},
                                     {"esif": [True]*8}, {"esif_status": "unavailable"}])
def test_bad_frame_rejected(tmp_path, changes):
    with connect(tmp_path / "observations.sqlite") as db:
        with pytest.raises(ValueError):
            record(db, "a", 0, dict(frame(), **changes))
        assert db.execute("select count(*) from observations").fetchone()[0] == 0


def test_duplicate_is_not_overwritten(tmp_path):
    with connect(tmp_path / "observations.sqlite") as db:
        record(db, "a", 0, frame())
        with pytest.raises(sqlite3.IntegrityError):
            record(db, "a", 0, dict(frame(), thm0_dk=3362))
        assert db.execute("select thm0_dk from observations").fetchone()[0] == 3352


def test_pilot_task_is_bounded_and_does_not_repeat_daily():
    import xml.etree.ElementTree as ET

    from esif_task import task_xml
    from hardware_task import NS

    root = ET.fromstring(task_xml('S-1-5-21-1', '2026-12-04T15:00:00', '2026-12-05T15:00:00',
        r'D:\warehouse\venv\Scripts\pythonw.exe', r'D:\warehouse\pilot\esif_store.py'))
    def get(name):
        return root.findtext('.//{'+NS+'}'+name)
    assert root.find('.//{'+NS+'}CalendarTrigger') is None
    assert get('Interval') == 'PT1M'
    assert get('Duration') == 'P1D'
    assert get('EndBoundary') == '2026-12-05T15:00:00'
    assert get('WakeToRun') == 'false'
    assert get('RunLevel') == 'LeastPrivilege'
    assert get('MultipleInstancesPolicy') == 'IgnoreNew'
    assert get('StartWhenAvailable') == 'false'
    assert get('DisallowStartIfOnBatteries') == 'true'
    assert get('StopIfGoingOnBatteries') == 'true'


def test_collector_fixed_command_and_atomic_batch(tmp_path, monkeypatch, capsys):
    import json
    import subprocess

    import esif_store

    monkeypatch.setattr(esif_store, 'ROOT', tmp_path)
    def run(command, **kwargs):
        assert command[-1] == esif_store.COLLECT
        assert kwargs['env']['THESEUS_ESIF_COUNT'] == '2'
        assert kwargs['env']['THESEUS_ESIF_INTERVAL'] == '1'
        assert kwargs['timeout'] == 58
        return subprocess.CompletedProcess(command, 0, json.dumps([frame(), frame()]), '')
    monkeypatch.setattr(esif_store.subprocess, 'run', run)
    esif_store.main(['--samples', '2', '--interval', '1'])
    assert json.loads(capsys.readouterr().out)['rows'] == 2
    with sqlite3.connect(tmp_path/'observations.sqlite') as db:
        assert db.execute('select count(*) from observations').fetchone()[0] == 2
    def malformed(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, json.dumps([frame(),dict(frame(), end_ms=0)]), '')
    monkeypatch.setattr(esif_store.subprocess, 'run', malformed)
    with pytest.raises(ValueError):
        esif_store.main(['--samples','2'])
    with sqlite3.connect(tmp_path/'observations.sqlite') as db:
        assert db.execute('select count(*) from observations').fetchone()[0] == 2


def test_incomplete_batch_and_capacity_refused(tmp_path, monkeypatch):
    import subprocess

    import esif_store

    monkeypatch.setattr(esif_store, 'ROOT', tmp_path)
    monkeypatch.setattr(esif_store.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess([],0,'[]',''))
    with pytest.raises(ValueError, match='incomplete'):
        esif_store.main(['--samples','2'])
    assert not (tmp_path/'observations.sqlite').exists()
    monkeypatch.setattr(esif_store, 'CAP', 16)
    (tmp_path/'observations.sqlite').write_bytes(b'x'*16)
    with pytest.raises(RuntimeError, match='cap'):
        connect(tmp_path/'observations.sqlite')


def test_register_without_overwriting_existing_task(tmp_path, monkeypatch):
    import subprocess

    import esif_task

    root = tmp_path/'store'
    pythonw = tmp_path/'venv/Scripts/pythonw.exe'
    pythonw.parent.mkdir(parents=True)
    pythonw.touch()
    monkeypatch.setattr(esif_task, 'ROOT', root)
    calls=[]
    def run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(args, 1 if '/Query' in args else 0)
    monkeypatch.setattr(esif_task.subprocess, 'run', run)
    monkeypatch.setattr(esif_task.subprocess, 'check_output', lambda a: b'"user","S-1-5-21-1"\n')
    esif_task.main(['--register'])
    assert (root/'pilot-task.xml').exists()
    assert calls[-1][:3] == ['schtasks','/Create','/TN']
    monkeypatch.setattr(esif_task.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess([],0))
    with pytest.raises(RuntimeError, match='already exists'):
        esif_task.main(['--register'])


def test_fully_unavailable_batch_persisted_but_returns_failure(tmp_path, monkeypatch):
    import json
    import subprocess

    import esif_store

    monkeypatch.setattr(esif_store, 'ROOT', tmp_path)
    missing = dict(frame(), esif=None, thm0_dk=None, esif_status='unavailable', thm0_status='unavailable')
    monkeypatch.setattr(esif_store.subprocess, 'run', lambda *a, **k: subprocess.CompletedProcess([],0,json.dumps([missing]),''))
    with pytest.raises(SystemExit) as exc:
        esif_store.main(['--samples','1'])
    assert exc.value.code == 2
    with sqlite3.connect(tmp_path/'observations.sqlite') as db:
        assert db.execute('select esif_status,thm0_status from observations').fetchall() == [('unavailable','unavailable')]


def test_explicit_admin_profile_preserves_other_task_fields():
    import xml.etree.ElementTree as ET

    from esif_task import task_xml
    from hardware_task import NS

    args = ('S-1-5-21-1', '2026-12-04T15:00:00', '2026-12-05T15:00:00', r'D:\warehouse\venv\Scripts\pythonw.exe', r'D:\warehouse\pilot\esif_store.py')
    plain = ET.fromstring(task_xml(*args))
    elevated = ET.fromstring(task_xml(*args, elevated=True))
    level = elevated.find('.//{'+NS+'}RunLevel')
    assert level.text == 'HighestAvailable'
    level.text = 'LeastPrivilege'
    assert ET.tostring(plain) == ET.tostring(elevated)
