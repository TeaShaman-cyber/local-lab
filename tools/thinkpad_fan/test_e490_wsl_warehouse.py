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

if __name__ == "__main__":
    unittest.main()
