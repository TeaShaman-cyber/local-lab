"""Reproduce the selected warehouse release and opt-in mirror configuration."""
import xml.etree.ElementTree as ET
from pathlib import PureWindowsPath

from hardware_task import NS, task_xml


def test_release_profile_only_changes_action_arguments():
    args = ("S-1-5-21-1", "2026-12-04T19:00:00")
    baseline = ET.fromstring(task_xml(*args))
    selected = ET.fromstring(task_xml(*args, source=PureWindowsPath(r"E:\local-lab-budget-373\tools\thinkpad_fan"), mirror_thermal=True))
    node = ".//{"+NS+"}Arguments"
    assert selected.findtext(node) == r'"E:\local-lab-budget-373\tools\thinkpad_fan\hardware_warehouse.py" --seconds 240 --mirror-thermal'
    selected.find(node).text = baseline.findtext(node)
    assert ET.tostring(selected) == ET.tostring(baseline)


def test_installer_does_not_replace_existing_task(tmp_path, monkeypatch):
    from unittest.mock import Mock

    import hardware_task
    import pytest

    source = tmp_path / "release"
    source.mkdir()
    (source / "hardware_warehouse.py").touch()
    monkeypatch.setattr(hardware_task, "gui_subsystem", lambda path: True)
    run = Mock()
    run.return_value.returncode = 0
    monkeypatch.setattr(hardware_task.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="task exists"):
        hardware_task.main(["--source", str(source), "--mirror-thermal"])
    assert run.call_count == 1
    assert "/Query" in run.call_args.args[0]


def test_installer_registers_explicit_profile(tmp_path, monkeypatch):
    from unittest.mock import Mock

    import hardware_task

    source = tmp_path / "release"
    source.mkdir()
    (source / "hardware_warehouse.py").touch()
    monkeypatch.setattr(hardware_task, "ROOT", tmp_path)
    monkeypatch.setattr(hardware_task, "gui_subsystem", lambda path: True)
    run = Mock()
    run.return_value.returncode = 1
    monkeypatch.setattr(hardware_task.subprocess, "run", run)
    monkeypatch.setattr(hardware_task.subprocess, "check_output", lambda args: b'"user","S-1-5-21-1"\n')
    hardware_task.main(["--source", str(source), "--mirror-thermal"])
    task = ET.parse(tmp_path / "task.xml")
    assert task.findtext(".//{"+NS+"}Arguments") == f'"{source / "hardware_warehouse.py"}" --seconds 240 --mirror-thermal'
    assert "/Create" in run.call_args.args[0]
