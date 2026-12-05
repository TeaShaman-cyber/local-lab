"""Bounded local ESIF/THM0 observation store; no physical sensor identity inferred."""
import argparse
import json
import os
import sqlite3
import subprocess
import uuid
from pathlib import Path

ROOT = Path("D:/theseus-hardware/esif-observations")
CAP = 64 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    capture TEXT NOT NULL, seq INTEGER NOT NULL,
    start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
    source_time_ms INTEGER,
    esif_status TEXT NOT NULL, thm0_status TEXT NOT NULL,
    d0 INTEGER, d1 INTEGER, d2 INTEGER, d3 INTEGER,
    d4 INTEGER, d5 INTEGER, d6 INTEGER, d7 INTEGER,
    thm0_dk INTEGER, PRIMARY KEY(capture,seq)
);
CREATE INDEX IF NOT EXISTS observation_time ON observations(start_ms);
"""
# Only the already-present Windows CIM provider is queried. No raw device
# identifiers, temperature-to-physical-sensor mapping, or direct hardware access.
COLLECT = r"""
$ErrorActionPreference='Stop'
$count=[int]$env:THESEUS_ESIF_COUNT
$interval=[int]$env:THESEUS_ESIF_INTERVAL
$channels=[int]$env:THESEUS_ESIF_CHANNELS
if($channels -notin @(7,8)){throw "invalid ESIF channel count"}
if($count -lt 1 -or $count -gt 10 -or $interval -lt 1 -or $interval -gt 5){throw "invalid observation limits"}
$rows=@()
for($i=0;$i -lt $count;$i++){
  $start=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
  $esif=$null; $zone=$null; $es='unavailable'; $zs='unavailable'
  try {
    $v=@(Get-CimInstance -Namespace root/wmi -ClassName EsifDeviceInformation -OperationTimeoutSec 3 |
      Where-Object {$_.InstanceName -like 'PCI\VEN_8086&DEV_1903*'} | Sort-Object InstanceName)
    $keys=@($v | ForEach-Object {$_.InstanceName.Split('_')[-1]})
    if($v.Count -eq $channels -and ($keys -join ',') -eq ((0..($channels-1)) -join ',') -and
       @($v | Where-Object {$null -eq $_.Temperature}).Count -eq 0){
      $esif=@($v | ForEach-Object {[long]$_.Temperature}); $es='ok'
    }
  } catch {}
  try {
    $v=@(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -OperationTimeoutSec 3 |
      Where-Object {$_.InstanceName -eq 'ACPI\ThermalZone\THM0_0'})
    if($v.Count -eq 1 -and $null -ne $v[0].CurrentTemperature){
      $zone=[long]$v[0].CurrentTemperature; $zs='ok'
    }
  } catch {}
  $rows+= [pscustomobject]@{start_ms=$start;end_ms=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds();
    esif=$esif; thm0_dk=$zone; esif_status=$es; thm0_status=$zs}
  if($i -lt $count-1){Start-Sleep -Seconds $interval}
}
ConvertTo-Json -InputObject $rows -Compress -Depth 4
"""


def connect(path):
    path = Path(path)
    if sum(p.stat().st_size for p in path.parent.glob(path.name+"*")) >= CAP:
        raise RuntimeError("observation storage cap reached")
    c = sqlite3.connect(path, timeout=2)
    try:
        if c.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise RuntimeError("WAL unavailable")
        c.execute("PRAGMA synchronous=FULL")
        c.execute("PRAGMA wal_autocheckpoint=100")
        page_size = c.execute("PRAGMA page_size").fetchone()[0]
        c.execute(f"PRAGMA max_page_count={CAP // page_size}")
        c.executescript(SCHEMA)
        return c
    except Exception:
        c.close()
        raise


def frame_row(capture, seq, frame):
    start, end = frame["start_ms"], frame["end_ms"]
    values, zone = frame["esif"], frame["thm0_dk"]
    es, zs = frame["esif_status"], frame["thm0_status"]
    def integer(x):
        return type(x) is int and 0 <= x <= 2**32-1
    if type(start) is not int or type(end) is not int or not 0 <= start <= end:
        raise ValueError("invalid collection bracket")
    if es not in ("ok", "unavailable") or zs not in ("ok", "unavailable"):
        raise ValueError("invalid source status")
    if ((es == "ok" and (not isinstance(values, list) or len(values) not in (7, 8) or not all(map(integer, values))))
            or (es == "unavailable" and values is not None)
            or (zs == "ok" and not integer(zone))
            or (zs == "unavailable" and zone is not None)):
        raise ValueError("invalid source values")
    return (capture, seq, start, end, None, es, zs, *(values + [None]*(8-len(values)) if values is not None else [None]*8), zone)


def record(db, capture, seq, frame):
    db.execute("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               frame_row(capture, seq, frame))


def collect_frames(samples, interval, *, timeout=58, channels=8):
    if channels not in (7, 8):
        raise ValueError("invalid ESIF channel count")
    env = dict(os.environ, THESEUS_ESIF_COUNT=str(samples), THESEUS_ESIF_INTERVAL=str(interval),
               THESEUS_ESIF_CHANNELS=str(channels))
    result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", COLLECT],
                            capture_output=True, text=True, timeout=timeout, check=True, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    frames = json.loads(result.stdout)
    if not isinstance(frames, list) or len(frames) != samples:
        raise ValueError("incomplete collection")
    return frames


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=10, choices=range(1,11))
    parser.add_argument("--interval", type=int, default=5, choices=range(1,6))
    args = parser.parse_args(argv)
    ROOT.mkdir(exist_ok=True, parents=True)
    path = ROOT / "observations.sqlite"
    frames = collect_frames(args.samples, args.interval)
    capture = uuid.uuid4().hex
    db = connect(path)
    try:
        with db:
            for seq, frame in enumerate(frames):
                record(db, capture, seq, frame)
        esif_ok = sum(f["esif_status"] == "ok" for f in frames)
        thm0_ok = sum(f["thm0_status"] == "ok" for f in frames)
        print(json.dumps({"capture": capture, "rows": len(frames),
                          "esif_ok": esif_ok, "thm0_ok": thm0_ok}))
        if not esif_ok and not thm0_ok:
            raise SystemExit(2)
    finally:
        db.close()


if __name__ == "__main__":
    main()
