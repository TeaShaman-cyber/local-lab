# P71 passive Hardware Warehouse — test candidate

This is a separate research collector, NOT TPFanControl, NOT a Lenovo
driver, and NOT an official upstream release. No fan command, EC/MSR
register access, microphone recording, network upload or scheduled task.
P71 live hardware compatibility is not yet established.

## 1. Official TPFan test first

Follow the maintainer's instructions in
https://github.com/mews-se/TPFanCtrl2/issues/8#issuecomment-7306974010 .
Use the official 2.8.1 release files and the x64 test executable from
https://github.com/mews-se/TPFanCtrl2/actions/runs/46449867096 .
Do not run two fan controllers simultaneously. Set Log2File=1 in its INI
as instructed by the maintainer; optional Log2csv=1 records displayed
RPM for both fans. Use normal cooling and ordinary workload only.
If anything seems wrong, switch to BIOS mode and stop the test.
The ordinary log and BIOS/EC versions are enough for upstream.

## 2. Optional independent local collection

Extract the complete ZIP to a new directory on a local NTFS drive; keep
the EXE with its accompanying _internal directory. No Python installation
or additional driver required for this collector.

Open PowerShell in the extracted directory. Substitute the actual TPFan
directory below. A log-only test does not need administrator privileges:

```powershell
.\P71Warehouse.exe --self-test
.\P71Warehouse.exe --source "C:\TPFan" --output "$env:USERPROFILE\P71-telemetry" --seconds 0
```

For a 60-second optional passive ACPI trace, open PowerShell as
Administrator, in the same directory:

```powershell
.\P71Warehouse.exe --source "C:\TPFan" --output "$env:USERPROFILE\P71-telemetry" --seconds 60
```

No load generation. Keep the existing fan configuration. The collector
exits on its own; repeat manually when useful. ETW uses only
Microsoft-Windows-Kernel-Acpi diagnostic/thermal keywords, a circular
16 MiB trace and an explicit 1–240 second window. Storage admission is
the existing 5 GiB warehouse budget with 1 GiB headroom and 10 GiB
free-space reserve. No automatic deletion. It refuses to take over an
existing trace session. If a capture fails, the log evidence is still
committed; DEGRADED means optional telemetry was not fully collected.
An interrupted native session may need inspection in Event Trace
Sessions; do not stop an unrelated session.

The local hardware.duckdb and acpi-etl directory may include identifying
data. They stay private by default. Source snapshots retain complete
lines and deduplicate identical file contents; growing snapshots
overlap. They are not independent samples. Log-only mode does not claim
any direct EC measurement or ETW coverage.

## 3. Sharing, only if you choose

After the collector exits:

```powershell
.\P71Warehouse.exe --output "$env:USERPROFILE\P71-telemetry" --share "$env:USERPROFILE\P71-share.duckdb"
```

The new database contains only allowlisted numeric CSV rows (reported,
possibly stale RPM and level, not verified per-fan physical states) and
bounded ACPI summary JSON. It excludes raw logs, event payloads, local
paths, process IDs and audio. CSV time is local time-of-day, not UTC;
source SHA and line index retain snapshot provenance; overlaps remain.
No unrecognized CSV format is guessed. Inspect the result before
sharing; timing and hardware characteristics may still be sensitive.
Keep the full private DB unless you explicitly choose to share a reviewed
copy. No upload is performed by the tool. A GitHub attachment or a
private agreed channel can carry the export.

Rollback: close the program normally; delete the extracted package if
unwanted. No task, service or configuration is installed. Preserve or
delete your local telemetry at your discretion.

This test candidate is distributed separately from the upstream project.
See build-info.txt and SHA256SUMS for source and package identity.
