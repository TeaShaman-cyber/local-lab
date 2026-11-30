# BotHub billing collection (#356)

Canonical code for the portable read-only collector. The Windows installation
`C:\Apps\theseus-metrics\bothub-usage-metrics.py` is the predecessor, not a
dependency of this version.

The existing inference proxy `bothub-api` targets the OpenAI-compatible host.
Billing instead uses `https://bothub.chat/`. The owner approved provisioning
`bothub-billing` on exe.dev through the native SSH integration command, with the
credential supplied on stdin on the laptop, not in Git or the guest. The
account and XLSX endpoints independently returned HTTP 200 on 2026-11-30;
inference model listing remained HTTP 200. See issue #356 for operational evidence.

Run from the authorized VM:

    python3 -B tools/bothub_usage/collect.py

This emits a private JSON snapshot of the trailing seven days, using provider
CAPS and RUB, not a tariff estimate. Group by model, upstream provider and a
pseudonym of the report API Key field. Never emit raw keys or individual
transaction rows, or publish the snapshot in Git/public CI. The pseudonym is
not an authorization token or an anonymization guarantee. No key field means
unknown; blank cache counts make the group cache total unknown. Invalid
billing schema or number fails closed. Explicit window and last-success
timestamp distinguish snapshots from cumulative counters; never sum successive
overlapping snapshots. Non-200/parse failures yield a failed read, not zero spend.

Offline verification: `python3 -B -m unittest discover -s tools/bothub_usage`.
The existing repository QA gate also discovers these tests. Live smoke is
read-only and is deliberately not run on GitHub Actions.

## Cloud delivery and schedule

The publisher uses the already attached Grafana OTLP HTTP proxy
`dreaming-grafana-otlp-v2` at `/otlp/v1/logs`. Its credential originated
from the shared Hindsight OTLP configuration and remains provider-held.
A synthetic probe was independently read from the same private Grafana Loki
stack on 2026-11-30. Owner requested reuse without further secret transfers;
the separate service name is `bothub`, not Dreaming Worker. No proxy or
Dreaming configuration is changed. The native Grafana catalog integration
serves the management API; Loki catalog setup would require another credential
provisioning. The existing OTLP route avoids that work.

On failed provider read emit only a health record with read_ok=0.
On delivery failure return nonzero and log only the exception class.
HTTP 204 or HTTP 200 without rejected records is accepted.

The records are rolling seven-day snapshots, not transaction deltas.
Use the stream selector:

    {service_name="bothub",deployment_environment_name="production"}

Filter with `| json | kind="health"` or `| json | kind="group"`.
Group records carry window_start_unix and window_end_unix. Select the most
recent successful complete window (health.group_count must match the group records), then aggregate its groups; do not sum
successive snapshots. Missing cache counts remain null. Private API-key
pseudonyms must never be copied into public issues or artifacts.

## Install after ingestion authority is verified

Run as the governed exe.dev user from the accepted Git revision:

    install -d -m 700 ~/.local/share/theseus/bothub-billing ~/.config/systemd/user
    install -m 600 tools/bothub_usage/collect.py tools/bothub_usage/publish.py ~/.local/share/theseus/bothub-billing/
    install -m 644 tools/bothub_usage/bothub-billing.service tools/bothub_usage/bothub-billing.timer ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user start bothub-billing.service

Check the service exit and independent Grafana query. Only then:

    systemctl --user enable --now bothub-billing.timer
    systemctl --user list-timers bothub-billing.timer

The timer runs every five minutes. Linger is already enabled on the selected VM.
Rollback: disable the timer and restore the old laptop collector if retired.
Retire only BotHub writers, not the shared Windows task or unrelated providers.
Preserve existing Prometheus consumers until the dashboard migration is verified.

## Existing host dashboard and retirement

The two BotHub panels (40/41) on `theseus-host` have versioned Loki queries
in `host-panel-queries.json`. These select the latest successful window within
15 minutes, require the expected group count, and sum only its model groups.
Apply only after independently checking those queries and collecting a full
cloud snapshot. The patch refuses unexpected panel changes and uses Grafana's
dashboard version check; never force overwrite.

    export GCX_KEYCHAIN=on
    gcx --context tealaphid71 api /api/dashboards/uid/theseus-host |
      python3 -B tools/bothub_usage/host_panels.py |
      gcx --context tealaphid71 api /api/dashboards/db -d @-

Read back both queries and compare their results with the latest complete
billing snapshot. The health record retains balance, available CAPS, plan
type, allowance and RUB plan price (unknown if currency is not RUB).
Retire only the two BotHub subprocess invocations and their obsolete
Prometheus textfiles in the shared Windows provider wrapper; preserve RunInfra
and the scheduler. Retain the old scripts for rollback.

Status on 2026-11-30: billing proxy and real report read VERIFIED. Shared
OTLP transport synthetic write and independent Loki read VERIFIED. Real
billing readback verified all groups of a successful window. Earlier separate
Loki proxy provisioning failed; it is no longer needed. Timer, dashboard and
laptop retirement have separate runtime acceptance checks recorded in #356.
No private reports or credentials belong in Git.
