"""Publish bounded billing snapshots to the existing private Grafana Loki stack."""
import json
import time
import urllib.request

from collect import collect

PUSH = "https://finops-grafana-loki.int.exe.xyz/loki/api/v1/push"


def payload(snapshot, timestamp):
    health = {k: v for k, v in snapshot.items() if k != "groups"}
    lines = [dict(health, kind="health")]
    if snapshot["read_ok"]:
        lines.extend(dict(g, kind="group", window_end_unix=snapshot["window_end_unix"],
                          window_start_unix=snapshot["window_start_unix"])
                     for g in snapshot["groups"])
    return {"streams": [{"stream": {"service_name": "bothub", "log_type": "billing",
                                    "host": "theseus-exe-shell-probe", "job": "bothub-billing"},
                         "values": [[str(timestamp), json.dumps(line, ensure_ascii=True,
                                                               allow_nan=False)]
                                    for line in lines]}]}


def push(snapshot):
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    req = urllib.request.Request(PUSH, data=json.dumps(payload(snapshot, time.time_ns())).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as reply:
        if reply.status != 204:
            raise ValueError("unexpected Loki response")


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
