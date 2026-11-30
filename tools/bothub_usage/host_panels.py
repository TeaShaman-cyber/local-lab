"""Generate a version-checked patch of just the two existing BotHub host panels."""
import copy
import json
import sys
from pathlib import Path

OLD = {"40": "sort_desc(bothub_caps_spent)", "41": "sort_desc(bothub_requests)"}


def patch_dashboard(original, targets):
    dashboard = copy.deepcopy(original["dashboard"])
    if dashboard["uid"] != "theseus-host" or set(targets) != set(OLD):
        raise ValueError("unexpected dashboard or panel set")
    seen = set()
    for panel in dashboard["panels"]:
        ident = str(panel.get("id"))
        if ident not in OLD:
            continue
        if ident in seen:
            raise ValueError("duplicate panel")
        seen.add(ident)
        existing = panel.get("targets", [])
        if existing != [targets[ident]]:
            if len(existing) != 1 or existing[0].get("expr") != OLD[ident]:
                raise ValueError("panel changed outside migration")
        panel["targets"] = [targets[ident]]
        panel["datasource"] = targets[ident]["datasource"]
        panel["description"] = ("Provider billing, trailing seven days. "
                                "Latest complete successful snapshot within 15 minutes; "
                                "missing data is not zero.")
    if seen != set(OLD):
        raise ValueError("missing panel")
    return {"dashboard": dashboard, "folderUid": original["meta"].get("folderUid", ""),
            "overwrite": False, "message": "Local Lab #356: cloud BotHub billing"}


if __name__ == "__main__":
    targets = json.loads(Path(__file__).with_name("host-panel-queries.json").read_text())
    print(json.dumps(patch_dashboard(json.load(sys.stdin), targets)))
