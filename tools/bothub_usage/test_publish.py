import json
import unittest

from publish import payload, validate_reply


class PublishTests(unittest.TestCase):
    def test_snapshot_preserves_window_and_unknown(self):
        snap = {"read_ok": 1, "window_start_unix": 10, "window_end_unix": 20,
                "last_success_timestamp_seconds": 21, "available_caps": None,
                "groups": [{"model": "m", "provider": "p", "api_key_id": "anon",
                            "caps": "1.25", "rub": "0.01", "requests": 1,
                            "prompt_tokens": 100, "completion_tokens": 3,
                            "cached_tokens": None, "cache_known_rows": 0}]}
        result = payload(snap, 21000000000)
        resource = result["resourceLogs"][0]
        attrs = {a["key"]: a["value"]["stringValue"] for a in resource["resource"]["attributes"]}
        self.assertEqual(attrs["service.name"], "bothub")
        records = resource["scopeLogs"][0]["logRecords"]
        self.assertTrue(all(r["timeUnixNano"] == "21000000000" for r in records))
        lines = [json.loads(r["body"]["stringValue"]) for r in records]
        self.assertEqual(lines[0]["group_count"], 1)
        self.assertEqual(lines[0]["window_start_unix"], 10)
        self.assertIsNone(lines[0]["available_caps"])
        self.assertEqual(lines[1]["rub"], "0.01")
        self.assertIsNone(lines[1]["cached_tokens"])
        self.assertEqual(lines[1]["window_end_unix"], 20)

    def test_failure_does_not_emit_zero_spend(self):
        result = payload({"read_ok": 0, "error_class": "ValueError"}, 42)
        lines = result["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]["body"]["stringValue"]), {"read_ok": 0, "error_class": "ValueError", "kind": "health"})

    def test_partial_otlp_rejection_is_not_success(self):
        validate_reply(204, b"")
        validate_reply(200, b"{}")
        validate_reply(200, b'{"partialSuccess":{"rejectedLogRecords":"0"}}')
        with self.assertRaises(ValueError):
            validate_reply(200, b'{"partialSuccess":{"rejectedLogRecords":"1"}}')
        with self.assertRaises(ValueError):
            validate_reply(200, b'not-json')
        with self.assertRaises(ValueError):
            validate_reply(202, b"")
