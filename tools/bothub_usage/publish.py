"""Publish bounded billing snapshots to the existing private Grafana Loki stack."""
import json
import time
import urllib.request

from collect import collect

PUSH = "https://dreaming-grafana-otlp-v2.int.exe.xyz/otlp/v1/logs"


def payload(snapshot, timestamp):
    health = {k: v for k, v in snapshot.items() if k != "groups"}
    if snapshot["read_ok"]:
        health["group_count"] = len(snapshot["groups"])
    lines = [dict(health, kind="health")]
    if snapshot["read_ok"]:
        lines.extend(dict(g, kind="group", window_end_unix=snapshot["window_end_unix"],
                          window_start_unix=snapshot["window_start_unix"])
                     for g in snapshot["groups"])
    attributes = {"service.name": "bothub", "deployment.environment.name": "production",
                  "host.name": "theseus-exe-shell-probe"}
    records = [{"timeUnixNano": str(timestamp), "severityNumber": 9,
                "severityText": "INFO",
                "body": {"stringValue": json.dumps(line, ensure_ascii=True, allow_nan=False)}}
               for line in lines]
    return {"resourceLogs": [{
        "resource": {"attributes": [{"key": k, "value": {"stringValue": v}}
                                    for k, v in attributes.items()]},
        "scopeLogs": [{"scope": {"name": "theseus.finops"}, "logRecords": records}],
    }]}


def validate_reply(status, body):
    if status == 204 and not body:
        return
    if status != 200:
        raise ValueError("unexpected OTLP response")
    result = json.loads(body)
    if not isinstance(result, dict):
        raise ValueError("invalid OTLP response")
    partial = result.get("partialSuccess", {})
    if not isinstance(partial, dict) or int(partial.get("rejectedLogRecords", 0)) != 0:
        raise ValueError("OTLP rejected records")


def push(snapshot):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    req = urllib.request.Request(PUSH, data=json.dumps(payload(snapshot, time.time_ns())).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as reply:
        validate_reply(reply.status, reply.read(65537))


def main():
    try:
        snap = collect()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        snap = {"read_ok": 0, "error_class": type(exc).__name__}
    try:
        push(snap)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print("delivery_failed", type(exc).__name__)
        return 1
    print("delivery_ok", "read_ok", snap["read_ok"])
    return 0 if snap["read_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
