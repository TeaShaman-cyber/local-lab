import json
import unittest

from publish import payload


class PublishTests(unittest.TestCase):
    def test_snapshot_preserves_window_and_unknown(self):
        snap = {"read_ok": 1, "window_start_unix": 10, "window_end_unix": 20,
                "last_success_timestamp_seconds": 21, "available_caps": None,
                "groups": [{"model": "m", "provider": "p", "api_key_id": "anon",
                            "caps": "1.25", "rub": "0.01", "requests": 1,
                            "prompt_tokens": 100, "completion_tokens": 3,
                            "cached_tokens": None, "cache_known_rows": 0}]}
        result = payload(snap, 21000000000)
        stream = result["streams"][0]
        self.assertEqual(stream["stream"]["service_name"], "bothub")
        lines = [json.loads(v[1]) for v in stream["values"]]
        self.assertEqual(lines[0]["window_start_unix"], 10)
        self.assertIsNone(lines[0]["available_caps"])
        self.assertEqual(lines[1]["rub"], "0.01")
        self.assertIsNone(lines[1]["cached_tokens"])
        self.assertEqual(lines[1]["window_end_unix"], 20)

    def test_failure_does_not_emit_zero_spend(self):
        result = payload({"read_ok": 0, "error_class": "ValueError"}, 42)
        lines = result["streams"][0]["values"]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0][1]), {"read_ok": 0, "error_class": "ValueError", "kind": "health"})
