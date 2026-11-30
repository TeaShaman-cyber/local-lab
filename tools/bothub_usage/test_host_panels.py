import copy
import unittest

from host_panels import patch_dashboard

BASE = {"dashboard": {"uid": "theseus-host", "version": 7, "panels": [
    {"id": 40, "targets": [{"expr": "sort_desc(bothub_caps_spent)", "refId": "A"}]},
    {"id": 41, "targets": [{"expr": "sort_desc(bothub_requests)", "refId": "A"}]},
    {"id": 42, "targets": [{"expr": "other"}]},
]}, "meta": {"folderUid": "folder"}}


class HostPanelTests(unittest.TestCase):
    def test_only_owned_queries_are_changed(self):
        new = {"40": {"expr": "new1", "datasource": {"type": "loki", "uid": "logs"}},
               "41": {"expr": "new2", "datasource": {"type": "loki", "uid": "logs"}}}
        original = copy.deepcopy(BASE)
        result = patch_dashboard(BASE, new)
        self.assertEqual(BASE, original)
        self.assertEqual(result["dashboard"]["version"], 7)
        self.assertEqual(result["dashboard"]["panels"][2], BASE["dashboard"]["panels"][2])
        self.assertEqual(result["dashboard"]["panels"][0]["targets"], [new["40"]])
        self.assertFalse(result["overwrite"])

    def test_concurrent_panel_change_rejected(self):
        changed = copy.deepcopy(BASE)
        changed["dashboard"]["panels"][0]["targets"][0]["expr"] = "custom"
        with self.assertRaises(ValueError):
            patch_dashboard(changed, {"40": {"expr": "new1", "datasource": {}},
                                      "41": {"expr": "new2", "datasource": {}}})
