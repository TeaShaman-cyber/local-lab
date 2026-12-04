"""Register a finite ESIF observation pilot with explicit launch profile."""
import argparse
import csv
import datetime as dt
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath

from esif_store import ROOT
from hardware_task import NS
from hardware_task import task_xml as warehouse_xml

NAME = "Theseus ESIF Observation Pilot"


def task_xml(sid, start, end, pythonw, script, *, elevated=False):
    if not sid.startswith("S-1-") or PureWindowsPath(pythonw).name.lower() != "pythonw.exe":
        raise ValueError("invalid principal or interpreter")
    if dt.datetime.fromisoformat(end) - dt.datetime.fromisoformat(start) != dt.timedelta(days=1):
        raise ValueError("pilot must end after one day")
    root = ET.fromstring(warehouse_xml(sid, start))
    def q(name):
        return "{"+NS+"}"+name
    trigger = root.find(".//"+q("CalendarTrigger"))
    trigger.tag = q("TimeTrigger")
    trigger.remove(trigger.find(q("ScheduleByDay")))
    boundary = ET.Element(q("EndBoundary"))
    boundary.text = end
    trigger.insert(list(trigger).index(trigger.find(q("StartBoundary")))+1, boundary)
    fields = {
        "Interval": "PT1M", "StopAtDurationEnd": "true",
        "RunLevel": "HighestAvailable" if elevated else "LeastPrivilege", "StartWhenAvailable": "false",
        "DisallowStartIfOnBatteries": "true", "StopIfGoingOnBatteries": "true",
        "ExecutionTimeLimit": "PT1M", "Command": str(pythonw),
        "Arguments": subprocess.list2cmdline([str(script)]),
        "WorkingDirectory": str(ROOT),
    }
    for key, value in fields.items():
        root.find(".//"+q(key)).text = value
    return ET.tostring(root, encoding="utf-16", xml_declaration=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--register", action="store_true", required=True)
    parser.add_argument("--elevated", action="store_true", help="Use the already authorized administrator launch context for WMI")
    args = parser.parse_args(argv)
    if subprocess.run(["schtasks", "/Query", "/TN", NAME], capture_output=True).returncode == 0:
        raise RuntimeError("pilot task already exists; inspect before replacing")
    sid = next(csv.reader(subprocess.check_output(
        ["whoami", "/user", "/fo", "csv", "/nh"]).decode("utf-8", errors="replace").splitlines()))[1]
    start = (dt.datetime.now()+dt.timedelta(minutes=1)).replace(microsecond=0)
    end = start+dt.timedelta(days=1)
    ROOT.mkdir(exist_ok=True, parents=True)
    pythonw = ROOT.parent/"venv/Scripts/pythonw.exe"
    if not pythonw.is_file():
        raise RuntimeError("existing interpreter unavailable")
    path = ROOT/"pilot-task.xml"
    path.write_bytes(task_xml(sid, start.isoformat(), end.isoformat(), str(pythonw),
                              str(Path(__file__).with_name("esif_store.py").resolve()), elevated=args.elevated))
    subprocess.run(["schtasks", "/Create", "/TN", NAME, "/XML", str(path)], check=True)


if __name__ == "__main__":
    main()
