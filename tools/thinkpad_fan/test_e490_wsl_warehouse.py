import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import e490_wsl_warehouse as e


class E490WslTest(unittest.TestCase):
    def test_transport_local_roles_only(self):
        with patch.object(e.subprocess, "run", return_value=Mock(returncode=0, stdout=b"ok")) as run:
            self.assertEqual(e.psql("telemetry_reader", sql="select 1"), b"ok")
            args = run.call_args.args[0]
            self.assertEqual(args[:4], ["wsl.exe", "-d", "Ubuntu-24.04", "--"])
            self.assertIn("telemetry_reader", args)
            self.assertNotIn("-u", args)
            with self.assertRaises(ValueError):
                e.psql("postgres", sql="select 1")
            self.assertEqual(run.call_count, 1)

    def test_incomplete_trace_does_not_starve_complete_capture(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("segment-1", "segment-2", "segment-3"):
                (root / "acpi-etl" / name).mkdir(parents=True)
            for name in ("segment-2", "segment-3"):
                (root / "acpi-etl" / name / "anchors.json").touch()
            with patch.object(e.remaining, "known_traces", return_value={"old"}), \
                 patch.object(e.remaining, "trace_identity", side_effect=["old", "new"]), \
                 patch.object(e, "import_capture") as deliver:
                self.assertEqual(e.import_traces(root), (1, 1, 0))
                deliver.assert_called_once_with(root / "acpi-etl" / "segment-3", "new")

    def test_capture_failure_does_not_starve_polls(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(e.hw, "check_room"), patch.object(e.hw, "capture", side_effect=RuntimeError("capture")), \
                 patch.object(e.polls, "import_log") as poll, patch.object(e, "import_traces", return_value=(0,0,0)), \
                 patch.object(e.remaining, "import_windows"):
                status=e.run(root,30)
                self.assertEqual(status["result"],"DEGRADED")
                poll.assert_called_once_with(root/"warehouse",root/"TPFan"/"TPFanControl.log")

    def test_sql_failure_and_ambiguous_input(self):
        with patch.object(e.subprocess, "run", return_value=Mock(
                returncode=1, stderr=b"database unavailable")):
            with self.assertRaisesRegex(RuntimeError, "database unavailable"):
                e.psql("telemetry_reader", sql="select 1")
        with self.assertRaises(ValueError):
            e.psql("telemetry_ingest", sql="select 1", data=b"test")

    def test_capture_projection_preserves_e490_mode(self):
        batch = {"capture_batches": [("sha", 1, 2, 0, 0, "circular16MiB")],
                 "acpi_reports": [("sha", 1, {"sha": "sha", "mode": "circular16MiB"})]}
        with patch.object(e.remaining, "compact_trace", return_value=batch), \
             patch.object(e.remaining, "deliver") as deliver:
            e.import_capture(Path("segment-1"), "sha")
            result = deliver.call_args.args[0]
            self.assertEqual(result["capture_batches"][0][-1], "acpi-only/circular16MiB")
            self.assertEqual(result["acpi_reports"][0][2]["mode"], "acpi-only/circular16MiB")

    def test_capture_budget_reports_backlog(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for n in range(3):
                folder = root / "acpi-etl" / f"segment-{n}"
                folder.mkdir(parents=True)
                (folder / "anchors.json").touch()
            with patch.object(e, "TRACE_LIMIT", 1), \
                 patch.object(e.remaining, "known_traces", return_value=set()), \
                 patch.object(e.remaining, "trace_identity", side_effect=["a", "b", "c"]), \
                 patch.object(e, "import_capture") as deliver:
                self.assertEqual(e.import_traces(root), (1, 0, 2))
                self.assertEqual(deliver.call_count, 1)

    def test_status_and_receipt_on_import_only(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "warehouse").mkdir()
            args = ["profile", "--root", str(root), "--import-only"]
            with patch("sys.argv", args), patch.object(e.cpu_pg, "psql"), \
                 patch.object(e, "run", return_value={"result": "OK", "stages": {}}) as run:
                self.assertEqual(e.main(), 0)
                run.assert_called_once_with(root, 30, capture=False, cpu_seconds=0, acoustic=False, esif=False)
            receipt = (root / "warehouse" / "wsl-warehouse-last.json").read_text()
            self.assertIn('"result": "OK"', receipt)

    def test_failure_receipt(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "warehouse").mkdir()
            with patch("sys.argv", ["profile", "--root", str(root)]), \
                 patch.object(e.cpu_pg, "psql"), patch.object(e, "run", side_effect=RuntimeError("disk budget")):
                self.assertEqual(e.main(), 1)
            receipt = (root / "warehouse" / "wsl-warehouse-last.json").read_text()
            self.assertIn('"result": "FAILED"', receipt)
            self.assertIn("disk budget", receipt)

    def test_catalog_uses_committed_keys_only(self):
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = [("a" * 64, "file", 12, 3)]
        db = Mock()
        db.connect.return_value.__enter__ = Mock(return_value=conn)
        db.connect.return_value.__exit__ = Mock(return_value=False)
        with patch.dict("sys.modules", {"duckdb": db}), patch.object(e.remaining, "deliver") as deliver:
            self.assertEqual(e.catalog_legacy(Path("warehouse")), 1)
            self.assertIn("JOIN capture_batches", conn.execute.call_args.args[0])
            deliver.assert_called_once_with({"etl_archive": [("a" * 64, "file", 12, 3)]})
            conn.execute.return_value.fetchall.return_value = [("bad", "file", 12, 3)]
            with self.assertRaises(ValueError):
                e.catalog_legacy(Path("warehouse"))
            self.assertEqual(deliver.call_count, 1)

    def test_import_only_reports_incomplete_trace(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(e.hw, "check_room"), patch.object(e.hw, "capture") as capture, \
                 patch.object(e.polls, "import_log"), patch.object(e, "import_traces", return_value=(1, 1, 0)), \
                 patch.object(e.remaining, "import_windows"):
                status = e.run(root, 30, capture=False)
                self.assertEqual(status["result"], "DEGRADED")
                self.assertEqual(status["stages"]["traces"]["result"], "DEGRADED")
                capture.assert_not_called()

    def test_main_catalog_and_invalid_interval(self):
        with patch("sys.argv", ["profile", "--root", "test", "--catalog-legacy"]), \
             patch.object(e.cpu_pg, "psql"), patch.object(e, "catalog_legacy", return_value=2):
            self.assertEqual(e.main(), 0)
        with patch("sys.argv", ["profile", "--root", "test", "--seconds", "0"]):
            with self.assertRaises(SystemExit):
                e.main()

    def test_cpu_sidecar_reuses_donor_schema_and_import(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch = {"schema": 1, "status": "unavailable", "samples": []}
            with patch.object(e.hw, "anchor", side_effect=[{"tick_before": 1}, {"tick_before": 2}]), \
                 patch.object(e, "collect_interval", return_value=batch):
                result = e.collect_cpu(root, 12)
            self.assertEqual(result["status"], "unavailable")
            folders = list((root / "cpu-msr" / "etl").glob("segment-*"))
            self.assertEqual(len(folders), 1)
            self.assertTrue((folders[0] / "anchors.json").is_file())
            self.assertEqual(e.cpu_pg.read_batch(folders[0])["cpu_batches"][0][-2:], ("unavailable", 0))

    def test_cpu_import_survives_capture_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(e.hw, "check_room"), patch.object(e.hw, "capture", return_value=Path("segment-1")), \
                 patch.object(e.polls, "import_log"), patch.object(e.remaining, "import_windows"), \
                 patch.object(e, "import_traces", return_value=(0,0,0)), \
                 patch.object(e, "collect_cpu", side_effect=RuntimeError("MSR")), \
                 patch.object(e.cpu_pg, "import_completed", return_value=1) as deliver:
                status = e.run(root, 30, cpu_seconds=12)
            self.assertEqual(status["result"], "DEGRADED")
            self.assertEqual(status["stages"]["cpu_import"]["detail"], 1)
            deliver.assert_called_once_with(root / "warehouse" / "cpu-msr")

    def test_acoustic_import_is_independent_and_reports_rejections(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(e.hw, "check_room"), patch.object(e.polls, "import_log"), \
                 patch.object(e.remaining, "import_windows"), \
                 patch.object(e, "import_traces", return_value=(0, 0, 0)), \
                 patch.object(e.remaining, "import_acoustic", return_value=(2, 1)) as importer:
                result = e.run(root, 30, capture=False, acoustic=True)
            importer.assert_called_once_with(root / "warehouse")
            self.assertEqual(result["stages"]["acoustic_import"]["result"], "DEGRADED")
            self.assertEqual(result["result"], "DEGRADED")


    def test_e490_seven_esif_values_preserve_missing_channel(self):
        import esif_store
        frame = {"start_ms": 1, "end_ms": 2, "esif": [46, 41, 40, 0, 71, 59, 59],
                 "esif_status": "ok", "thm0_status": "ok", "thm0_dk": 3532}
        row = esif_store.frame_row("test", 0, frame)
        self.assertEqual(row[7:], (46, 41, 40, 0, 71, 59, 59, None, 3532))
        with self.assertRaises(ValueError):
            esif_store.frame_row("test", 0, dict(frame, esif=[1]*6))

    def test_e490_esif_collection_explicit_profile(self):
        import json

        import esif_store
        frame = {"start_ms": 1, "end_ms": 2, "esif": [46, 41, 40, 0, 71, 59, 59],
                 "esif_status": "ok", "thm0_status": "ok", "thm0_dk": 3532}
        with patch.object(esif_store.subprocess, "run", return_value=Mock(stdout=json.dumps([frame]))) as call:
            self.assertEqual(esif_store.collect_frames(1, 1, channels=7), [frame])
            self.assertEqual(call.call_args.kwargs["env"]["THESEUS_ESIF_CHANNELS"], "7")
            with self.assertRaises(ValueError):
                esif_store.collect_frames(1, 1, channels=6)


    def test_esif_wsl_transport_reuses_transaction(self):
        with patch.object(e, "psql") as send:
            e.send_esif("esif", [("a", 0, 1, 2, None, "ok", "ok",
                                  46, 41, 40, 0, 71, 59, 59, None, 3532)])
            self.assertIn(b"INSERT INTO telemetry.esif", send.call_args.kwargs["data"])
            self.assertIn(b'""d7"":null', send.call_args.kwargs["data"])

    def test_esif_stage_uses_existing_capture(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(e.hw, "check_room"), patch.object(e.hw, "capture", return_value=Path("segment-1")), \
                 patch.object(e.polls, "import_log"), patch.object(e.remaining, "import_windows"), \
                 patch.object(e, "import_traces", return_value=(0, 0, 0)), \
                 patch.object(e, "collect_esif", return_value="capture-id") as collect:
                result = e.run(root, 30, esif=True)
            collect.assert_called_once_with(root / "warehouse")
            self.assertEqual(result["stages"]["esif_capture"]["detail"], "capture-id")


if __name__ == "__main__":
    unittest.main()
