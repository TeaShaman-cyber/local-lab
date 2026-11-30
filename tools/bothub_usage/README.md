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

Remaining migration: choose an authorized Grafana write transport scoped to
billing metrics, version the one-shot service and timer, independently verify
sink and freshness, then retire only the redundant laptop BotHub writer.
Do not reuse Dreaming-specific ingestion credentials by assumption. No live
Grafana writes, timers or laptop task changes in this patch.
