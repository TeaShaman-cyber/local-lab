# Alloy Linux deployment (#330, #299)

**Live since 2026-11-29:** Linux Alloy is the active writer. Windows Alloy is stopped/manual. This Compose profile
is intentionally opt-in; after activation it uses restart: unless-stopped. It
does not replace Hermes OTLP/Tempo, OhmGraphite, the independent Docker OTel
collector, or the local hardware warehouse.

## Preflight and exact image

- Linux Alloy v1.21.2 (same release as Windows), linux/amd64 manifest digest
  pinned in Compose. Compressed layers total 223,615,801 bytes before cache reuse.
  Do not blindly download on the metered laptop link (#299).
- Native windows_exporter v0.31.3 matches the embedded collector dependency
  observed in the Alloy profile. Official standalone amd64 EXE asset
  SHA256 a442b04096b16ee76300115604f739e9a3a2d482e2cbb308b0a141b5fd034631
  (22,472,632 bytes). Verify release digest and upstream signer certificate before service
  installation (self-signed, no trust-store modification); no broadened firewall rule or listener. The candidate YAML
  retains the nine collectors, textfile directory and process filter.
- Docker probe on spoklad using cached Python image, no pulls: OHM
  host.docker.internal:4445 and Docker proxy :2375 returned 200. Hermes and
  TPFan spool read-only mounts worked. Hindsight :8888 and Honcho :8000 were
  unreachable with their containers stopped; retain their targets and qualify
  on demand without starting unrelated services.
- Current live Windows exporter labels: job=integrations/windows,
  instance=spoklad. Preserve these and OHM's old instance. Preserve Hermes
  filename labels, all log processing/redaction rules, archive timestamps and
  TPFan snapshot label drop. Existing blackbox network probes need real
  Windows-vs-WSL VPN path validation, not just a successful HTTP response.

## Render without secrets

Use the pinned repo Python (PyYAML) and generate from the current Windows
template, rather than copying credentials or maintaining two divergent configs:

```sh
python tools/contracts/render_alloy_linux.py > /path/to/candidate/config.alloy
```

The renderer does not deploy. Compose reads the existing local env file
outside Git (never print rendered credentials or full compose config). Validate
using the exact image and `docker compose --profile cutover config --quiet`.
The old Windows config must remain readable by existing cost/limit query
scripts until their credential route is migrated separately.

## Acceptance before switching

1. Test windows_exporter as a temporary loopback-only process using the
   candidate YAML. Compare full metric families, labels and values against
   the existing native exporter; specifically textfile, process, thermalzone
   and CPU/network. Test from Docker. Preserve access to Windows-specific
   hardware sensors. Do not switch if a required family is missing.
2. Exercise the Linux candidate with synthetic data and local sinks, never
   a second production writer. Check labels, redaction, derived Hermes
   metrics, file offsets and Docker discovery/cursors. Preserve existing
   OTLP routes (separate from Alloy). Validate live source reachability.
3. Account for unread spool entries. At 2026-11-29 preflight 4,394 of
   4,462 recorded TPFan offsets reached EOF, 68 remained behind by
   1,574,623 bytes. These are moving read checkpoints, NOT Loki delivery
   receipts. Reconcile HTTP 400 errors and backlog before claiming cloud
   completeness; retain raw logs. No age-based skipping of TPFan or archive deletion.
   Snapshot filenames are also producer checkpoints; never move them
   independently of that contract. The file watcher slows discovery
   to 60s and immutable-file polling to 30s.
4. Quiesce exactly the old Alloy writer (not fan, warehouse, Hermes, or OTel
   services), verify stopped, preserve its complete storage/config backup,
   and migrate state into the independent named volume. Convert the three
   file position paths using the renderer's --positions and --stream
   arguments; retain labels/offsets, verify counts and byte bounds against
   files. Do not overwrite source positions. Docker cursor keys retain full
   discovery labels; verify they still match. Qualify remote-write WAL
   continuity and buffered log delivery before enabling production sending.
   Do not assume Windows-to-Linux portability of every persisted state file.
5. Only after source/state gates pass, activate the cutover profile once
   with a single cloud writer. Verify local and cloud freshness by each
   source, not only the Alloy ready endpoint. Measure Windows total CPU,
   WSL/container CPU, memory, file polling, request bytes, drops/retries and
   actual network use against comparable windows. Confirm reboot/autostart
   ordering with the configured restart policy. Keep old service config/state.

Rollback: stop the candidate, verify no second sender, restart the native
service with its original configuration/state. Account for records sent by
the candidate before replaying, and preserve both state copies. Do not claim
zero loss across unacknowledged async buffers. No deletion of either history.

## Verified offline

The exact image validates the projected full configuration with fake
credentials and no network. In the synthetic shadow, all log receivers were
redirected to local echo; one preexisting Hermes line was skipped using a
migrated position, one new line was emitted with old Windows filename label
and secret marker redacted, and archive/snapshot lines were emitted with
their expected labels. This is not live cloud/Windows exporter parity.

## Live receipt and metered profile

Cutover verified in #330: Windows exporter running Automatic; Linux Alloy ready
on localhost:12346; external state volume with 4494 migrated file positions.
Native config/state retained. 30 components healthy, fresh Windows/OHM/self
metrics and TPFan samples observed in Grafana. Hindsight/Honcho down while stopped.
Docker timestamps older than seven days were rejected by Loki; only Docker
logs older than 167h are now filtered locally in the pipeline, with explicit
counter, no raw log deletion. First corrected 560.8s: 398670 Loki request bytes,
860737 compressed Prometheus bytes, 0 Loki send failures, 1652 retried metric
samples. About 8 MB/h extrapolated payload, not billed wire traffic.

Next metered projection (#299): host/self/blackbox interval 60s; hardware
OhmGraphite and Hindsight/Honcho stay 30s. Drop internal fanout bookkeeping,
not source/alert metrics. Export encoded Loki request sum/count and compressed
Prometheus data/metadata counters once. No raw TPFan or Hermes content sampling.
This policy is a candidate until runtime readback confirms deployment; compare
same-load 5-minute windows and preserve error/maintenance events.

The runtime root and current config path are in INFRA-028. Use the repository
renderer and exact pinned image, never the legacy Windows apply script for Linux.
The external named volume must exist before Compose up; do not recreate or
remove it. First activation is explicit (--profile cutover). For subsequent
changes use validated in-place config reload if available or recreate only the
Alloy container with the same state. Check /-/ready, scrape target health,
remote counters and Grafana freshness. Keep the last-known-good rendered config
for rollback. Reboot ordering and historical cloud completeness remain unproven.
