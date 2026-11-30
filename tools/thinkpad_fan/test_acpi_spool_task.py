import xml.etree.ElementTree as ET

from acpi_spool_task import spool_task_xml
from hardware_task import NS


def test_task_is_windowless_single_writer_and_passive():
    root = ET.fromstring(spool_task_xml("S-1-5-21-1", "2026-11-30T16:34:00",
        r"D:\warehouse\venv\Scripts\pythonw.exe", r"D:\warehouse\reports\acpi_spool.py",
        r"D:\warehouse\hardware.duckdb", r"E:\spool\ACPI data", "l14"))
    def get(name):
        return root.findtext(".//{"+NS+"}"+name)
    assert get("Interval") == "PT5M"
    assert get("ExecutionTimeLimit") == "PT1M"
    assert get("MultipleInstancesPolicy") == "IgnoreNew"
    assert get("WakeToRun") == "false"
    assert get("StartWhenAvailable") == "false"
    assert get("RunLevel") == "LeastPrivilege"
    assert get("Command").endswith("pythonw.exe")
    assert '"E:\\spool\\ACPI data"' in get("Arguments")
    assert get("Arguments").endswith("l14 --limit 3")


def test_invalid_task_authority_and_interpreter_are_rejected():
    import pytest
    for sid, interpreter, platform in [("name", "pythonw.exe", "l14"), ("S-1-5-21-1", "python.exe", "l14"), ("S-1-5-21-1", "pythonw.exe", "other")]:
        with pytest.raises(ValueError):
            spool_task_xml(sid, "2026-11-30T16:34:00", interpreter, "a.py", "db", "spool", platform)
