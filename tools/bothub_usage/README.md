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

The publisher sends JSON log records to the private Loki integration
`finops-grafana-loki` at `/loki/api/v1/push`. It never receives a Grafana
credential. The destination is the existing Grafana Cloud stack; do not
reuse a Dreaming-specific integration. A successful response is HTTP 204.
On a failed provider read emit only a health record with read_ok=0.
On delivery failure return nonzero and log only the exception class.

The records are rolling seven-day snapshots, not transaction deltas.
Use the stream selector:

    {service_name="bothub",log_type="billing",job="bothub-billing"}

Filter with `| json | kind="health"` or `| json | kind="group"`.
Group records carry window_start_unix and window_end_unix. Select the most
recent successful complete window, then aggregate its groups; do not sum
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

Status on 2026-11-30: billing proxy and real report read VERIFIED. Loki
integration creation returned exit 1 after owner-approved SSH provisioning;
independent Reflection did not show an attachment. Delivery, timer activation
and laptop retirement are BLOCKED pending valid ingestion configuration.
No private reports or credentials belong in the repository.
