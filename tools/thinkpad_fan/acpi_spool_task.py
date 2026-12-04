"""Generate the passive ACPI spool task; registration is a separate action."""
import subprocess
import xml.etree.ElementTree as ET
from pathlib import PureWindowsPath

from acpi_spool import PLATFORMS, PROFILE_PATHS
from hardware_task import NS, task_xml


def spool_task_xml(sid, start, pythonw, script, platform, *, postgres=False):
    if postgres and platform != "l14":
        raise ValueError("PostgreSQL route is L14 only")
    if platform not in PLATFORMS:
        raise ValueError("unsupported platform")
    if not sid.startswith("S-1-"):
        raise ValueError("expected Windows SID")
    if PureWindowsPath(pythonw).name.lower() != "pythonw.exe":
        raise ValueError("expected windowless Python")
    root = ET.fromstring(task_xml(sid, start))
    fields = {
        "RunLevel": "LeastPrivilege",
        "StartWhenAvailable": "false",
        "ExecutionTimeLimit": "PT1M",
        "Command": str(pythonw),
        "Arguments": subprocess.list2cmdline([str(script), platform, "--limit", "3"] + (["--postgres"] if postgres else [])),
        "WorkingDirectory": str(PureWindowsPath(PROFILE_PATHS[platform][0]).parent),
    }
    for name, value in fields.items():
        root.find(".//{"+NS+"}"+name).text = value
    return ET.tostring(root, encoding="utf-16", xml_declaration=True)
