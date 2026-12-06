import json
import os
import tempfile
import unittest
from pathlib import Path

from correlate_observer import ReceiptError, correlate_observer, main, parse_receipt

RECEIPT = """schema=theseus.ec-observation.v1
offset=FanMode
started_ns=10000
verdict=Candidate { raw: 128 }
error=None
transport_candidate=true
physical_measurement_qualified=false
lease_hold_ns=500000
lease_release_ok=true
event phase=Pre at_ns=10 byte=8
event phase=Command at_ns=20 byte=10
event phase=Command at_ns=30 byte=8
call operation=ModuleLoad start_ns=0 end_ns=5000 outcome=Ok(())
call operation=Status start_ns=10000 end_ns=20000 outcome=Ok(())
clock=qpc pid=10 tid=20 frequency_hz=10000000 origin_before_ticks=1000 origin_after_ticks=1001
"""


def audit_fixture():
    return {
        "schema": "e490.scheduler.span-evidence.v2",
        "sha256": "a" * 64,
        "processed": True,
        "clock_type": 1,
        "cpu_coverage": 2,
        "focus_pid": 10,
        "focus_tid": 20,
        "qpc_frequency": 10_000_000,
        "anchor_frequency": 10_000_000,
        "anchor_before": 1000,
        "anchor_after": 1001,
        "source_cpu_count": 2,
        "window_start_qpc": 999,
        "window_end_qpc": 1202,
        "focus_switches": [
            {"qpc": 900, "cpu": 0, "old": 11, "new": 20},
            {"qpc": 1300, "cpu": 0, "old": 20, "new": 11},
        ],
        "focus_ready": [],
        "kernel_intervals": [{"kind": "ISR", "cpu": 1, "start_qpc": 1150, "end_qpc": 1190}],
        "structural_candidate": True,
        "correlation_candidate": True,
        "window_cpu_coverage_verified": True,
        "window_lifetime_bracketed": True,
        "anchor_frequency_matches_header": True,
        "anchor_inside_trace": True,
        "anchor_lifetime_bracketed": True,
        "focus_process_lifetime_bracketed": True,
        "focus_thread_lifetime_bracketed": True,
        "header_cpu_count": 2,
        "header_events_lost": 0,
        "buffers_lost": 0,
        "events_lost": 0,
        "focus_trace_invalid": 0,
        "focus_trace_identity_mismatches": 0,
        "focus_trace_dropped": 0,
        "focus_trace_complete": True,
        "kernel_interval_invalid": 0,
        "kernel_interval_dropped": 0,
        "kernel_intervals_complete": True,
        "span_evidence_candidate": True,
        "same_boot_verified": False,
        "interval_qualified": False,
        "boot_time_local": "2026-12-05T11:09:01.5000000+02:00",
    }


class ObserverReceiptCorrelationTests(unittest.TestCase):
    def test_maps_call_spans_and_keeps_other_cpu_isr_distinct(self):
        result = correlate_observer(
            RECEIPT,
            audit_fixture(),
            expected_boot_time="2026-12-05T11:09:01.5000000+02:00",
        )

        self.assertTrue(result["analysis_candidate"])
        self.assertTrue(result["provenance"]["external_boot_time_match"])
        status = next(item for item in result["spans"] if item["name"] == "Status")
        self.assertEqual(status["off_cpu_ticks_min"], 0)
        self.assertEqual(status["off_cpu_ticks_max"], 1)
        self.assertEqual(status["dpc_isr_preempted_ticks_min"], 0)
        self.assertEqual(status["dpc_isr_preempted_ticks_max"], 0)
        self.assertEqual(status["kernel_overlaps"][0]["possible_ticks"], 40)
        self.assertEqual(status["kernel_overlaps"][0]["focus_run_possible_ticks"], 0)
        self.assertEqual(result["summary"]["status_calls"], 1)
        self.assertEqual(result["summary"]["status_duration_ns"], 10_000)
        self.assertEqual(result["summary"]["phase_counts"], {"Pre": 1, "Command": 2})
        self.assertFalse(result["physical_measurement_qualified"])

    def test_without_external_boot_match_does_not_promote_correlation(self):
        result = correlate_observer(RECEIPT, audit_fixture())

        self.assertFalse(result["analysis_candidate"])
        self.assertIsNone(result["provenance"]["external_boot_time_match"])
        self.assertFalse(result["provenance"]["same_boot_verified"])

    def test_decoder_same_boot_flag_is_preserved(self):
        audit = audit_fixture()
        audit["same_boot_verified"] = True

        result = correlate_observer(RECEIPT, audit)

        self.assertTrue(result["analysis_candidate"])
        self.assertTrue(result["provenance"]["same_boot_verified"])
        self.assertIsNone(result["provenance"]["external_boot_time_match"])

    def test_rejects_identity_frequency_or_anchor_mismatch(self):
        for field, value in (
            ("focus_pid", 11),
            ("focus_tid", 21),
            ("qpc_frequency", 20_000_000),
            ("anchor_frequency", 20_000_000),
            ("anchor_before", 1001),
            ("anchor_after", 1002),
        ):
            with self.subTest(field=field):
                audit = audit_fixture()
                audit[field] = value
                with self.assertRaises(ReceiptError):
                    correlate_observer(RECEIPT, audit)

    def test_rejects_audit_window_that_does_not_cover_call(self):
        audit = audit_fixture()
        audit["window_end_qpc"] = 1199

        with self.assertRaises(ReceiptError):
            correlate_observer(RECEIPT, audit, expected_boot_time=audit["boot_time_local"])

    def test_incomplete_decoder_candidate_cannot_be_promoted(self):
        audit = audit_fixture()
        audit["span_evidence_candidate"] = False

        result = correlate_observer(
            RECEIPT,
            audit,
            expected_boot_time=audit["boot_time_local"],
        )

        self.assertFalse(result["analysis_candidate"])
        self.assertFalse(result["evidence"]["decoder_span_evidence_candidate"])

    def test_rejects_unrecognized_nonempty_receipt_record(self):
        damaged = RECEIPT.replace(
            "clock=qpc ",
            "unexpected diagnostic line\nclock=qpc ",
        )

        with self.assertRaises(ReceiptError):
            parse_receipt(damaged)

    def test_rejects_malformed_event_record_instead_of_silently_dropping_it(self):
        damaged = RECEIPT.replace("event phase=Pre at_ns=10 byte=8", "event phase=Pre at_ns=10 byte=999")

        with self.assertRaises(ReceiptError):
            parse_receipt(damaged)

    def test_rejects_malformed_call_record_instead_of_silently_dropping_it(self):
        damaged = RECEIPT.replace("end_ns=20000", "end_ns=2000x")

        with self.assertRaises(ReceiptError):
            parse_receipt(damaged)

    def test_rejects_malformed_or_missing_receipt_anchor(self):
        with self.assertRaises(ReceiptError):
            correlate_observer(RECEIPT.replace("clock=qpc ", "clock=wall "), audit_fixture())

    def test_isr_on_focus_cpu_is_counted_as_preemption(self):
        audit = audit_fixture()
        audit["kernel_intervals"][0]["cpu"] = 0

        result = correlate_observer(
            RECEIPT,
            audit,
            expected_boot_time=audit["boot_time_local"],
        )
        status = next(item for item in result["spans"] if item["operation"] == "Status")

        self.assertEqual(status["dpc_isr_preempted_ticks_min"], 40)
        self.assertEqual(status["dpc_isr_preempted_ticks_max"], 40)
        self.assertEqual(status["kernel_overlaps"][0]["focus_run_possible_ticks"], 40)

    def test_failed_call_outcome_cannot_be_promoted(self):
        result = correlate_observer(
            RECEIPT.replace("outcome=Ok(())", "outcome=Err(Timeout)"),
            audit_fixture(),
            expected_boot_time=audit_fixture()["boot_time_local"],
        )

        self.assertFalse(result["analysis_candidate"])
        self.assertFalse(result["summary"]["calls_succeeded"])

    def test_incomplete_cpu_coverage_cannot_be_promoted(self):
        audit = audit_fixture()
        audit["cpu_coverage"] = 1

        result = correlate_observer(
            RECEIPT,
            audit,
            expected_boot_time=audit["boot_time_local"],
        )

        self.assertFalse(result["analysis_candidate"])
        self.assertFalse(result["evidence"]["decoder_cpu_coverage_complete"])

    def test_non_qpc_trace_cannot_be_promoted(self):
        audit = audit_fixture()
        audit["clock_type"] = 2

        result = correlate_observer(
            RECEIPT,
            audit,
            expected_boot_time=audit["boot_time_local"],
        )

        self.assertFalse(result["analysis_candidate"])
        self.assertFalse(result["evidence"]["decoder_qpc_clock"])

    def test_unknown_kernel_interval_kind_is_rejected(self):
        audit = audit_fixture()
        audit["kernel_intervals"][0]["kind"] = "Firmware"

        with self.assertRaises(ReceiptError):
            correlate_observer(
                RECEIPT,
                audit,
                expected_boot_time=audit["boot_time_local"],
            )

    def test_transport_failure_cannot_be_promoted(self):
        result = correlate_observer(
            RECEIPT.replace("transport_candidate=true", "transport_candidate=false"),
            audit_fixture(),
            expected_boot_time=audit_fixture()["boot_time_local"],
        )

        self.assertFalse(result["analysis_candidate"])

    def test_receipt_cannot_claim_physical_measurement_qualification(self):
        with self.assertRaises(ReceiptError):
            correlate_observer(
                RECEIPT.replace(
                    "physical_measurement_qualified=false",
                    "physical_measurement_qualified=true",
                ),
                audit_fixture(),
                expected_boot_time=audit_fixture()["boot_time_local"],
            )

    def test_cli_rejects_receipt_path_outside_invocation_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            outside_receipt = root / "outside-receipt.txt"
            outside_receipt.write_text(RECEIPT, encoding="utf-8")
            (workspace / "audit.json").write_text(
                json.dumps(audit_fixture()),
                encoding="utf-8",
            )
            previous_cwd = Path.cwd()
            try:
                os.chdir(workspace)
                code = main(["--receipt", "../outside-receipt.txt", "--audit", "audit.json"])
            finally:
                os.chdir(previous_cwd)

            self.assertEqual(code, 2)

    def test_cli_rejects_output_path_outside_invocation_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            (workspace / "receipt.txt").write_text(RECEIPT, encoding="utf-8")
            (workspace / "audit.json").write_text(
                json.dumps(audit_fixture()),
                encoding="utf-8",
            )
            outside_output = root / "outside-result.json"
            previous_cwd = Path.cwd()
            try:
                os.chdir(workspace)
                code = main(
                    [
                        "--receipt",
                        "receipt.txt",
                        "--audit",
                        "audit.json",
                        "--expected-boot-time",
                        audit_fixture()["boot_time_local"],
                        "--output",
                        "../outside-result.json",
                    ]
                )
            finally:
                os.chdir(previous_cwd)

            self.assertEqual(code, 2)
            self.assertFalse(outside_output.exists())

    def test_cli_rejects_receipt_symlink_resolving_outside_invocation_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workspace = root / "workspace"
            workspace.mkdir()
            outside_receipt = root / "outside-receipt.txt"
            outside_receipt.write_text(RECEIPT, encoding="utf-8")
            link = workspace / "receipt-link.txt"
            try:
                link.symlink_to(outside_receipt)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlink creation unavailable: {exc}")
            (workspace / "audit.json").write_text(
                json.dumps(audit_fixture()),
                encoding="utf-8",
            )
            previous_cwd = Path.cwd()
            try:
                os.chdir(workspace)
                code = main(["--receipt", "receipt-link.txt", "--audit", "audit.json"])
            finally:
                os.chdir(previous_cwd)

            self.assertEqual(code, 2)

    def test_cli_rejects_output_that_would_overwrite_an_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "receipt.txt").write_text(RECEIPT, encoding="utf-8")
            (root / "audit.json").write_text(
                json.dumps(audit_fixture()),
                encoding="utf-8",
            )
            previous_cwd = Path.cwd()
            try:
                os.chdir(root)
                code = main(
                    [
                        "--receipt",
                        "receipt.txt",
                        "--audit",
                        "audit.json",
                        "--expected-boot-time",
                        audit_fixture()["boot_time_local"],
                        "--output",
                        "receipt.txt",
                    ]
                )
            finally:
                os.chdir(previous_cwd)

            self.assertEqual(code, 2)
            self.assertEqual((root / "receipt.txt").read_text(encoding="utf-8"), RECEIPT)

    def test_cli_writes_reproducible_json_and_returns_candidate_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            receipt_path = root / "observer.txt"
            audit_path = root / "audit.json"
            output_path = root / "correlation.json"
            receipt_path.write_text(RECEIPT, encoding="utf-8")
            audit_path.write_text(json.dumps(audit_fixture()), encoding="utf-8")
            previous_cwd = Path.cwd()
            try:
                os.chdir(root)
                code = main(
                    [
                        "--receipt",
                        "observer.txt",
                        "--audit",
                        "audit.json",
                        "--expected-boot-time",
                        audit_fixture()["boot_time_local"],
                        "--output",
                        "correlation.json",
                    ]
                )
            finally:
                os.chdir(previous_cwd)

            self.assertEqual(code, 0)
            result = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertTrue(result["analysis_candidate"])
            self.assertFalse(result["physical_measurement_qualified"])

    def test_receipt_raw_value_is_not_promoted_to_physical_measurement(self):
        result = correlate_observer(
            RECEIPT,
            audit_fixture(),
            expected_boot_time=audit_fixture()["boot_time_local"],
        )

        self.assertEqual(result["observer"]["verdict"], "Candidate { raw: 128 }")
        self.assertFalse(result["observer"]["receipt_physical_measurement_qualified"])
        self.assertFalse(result["physical_measurement_qualified"])


if __name__ == "__main__":
    unittest.main()
