"""Offline recovery of exact research snapshots; never run the live harness."""
import ast
import hashlib
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE / "experiments" / "aps-direct-20261201"
EXPECTED = {
    "aps_direct_control.py.txt": "6be03c749f0e7e6de06d9b2e44ed8cc08395394fec550282ba342712ed53b712",
    "aps_direct_live.py.txt": "827e46731496852e14ad40729822c3207486696d3ef6734d9c9950080dcb9c17",
    "test_aps_direct_control.py.txt": "1d75c3fd9a47322ab372a757c34f494873bbe518f0d48be19a223ccb907670cd",
    "ApsStatusMailbox.java.txt": "89261f59d992be30488f8fd5c083c59e36c6b55baf2fa102b2da63b76f9fbe6e",
    "ApsXyzMailbox.java.txt": "cf84ff08956a688093c61b9a4d8c30c36495fb042e6569f8ca838fc8157c646e",
    "AltFloor.java.txt": "9d69d8c98116d75d0072040890a051974f8ae3ff53408a29d496a87860ddfdc2",
    "AltFanDispatch.java.txt": "ac54638d0ddceb9d38c65fee56852733a4234db44c92686c657b4e6daeca1a5a",
}


def test_archived_source_identity():
    manifest = {}
    for line in (ARCHIVE / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split()
        assert name not in manifest
        manifest[name] = digest
    assert manifest == EXPECTED
    assert {p.name for p in ARCHIVE.glob("*.txt")} == EXPECTED.keys()
    for name, digest in EXPECTED.items():
        raw = (ARCHIVE / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        if name.endswith(".py.txt"):
            ast.parse(raw, filename=name)


def test_recover_original_fake_port_tests(tmp_path):
    for name in ("aps_direct_control.py", "test_aps_direct_control.py"):
        (tmp_path / name).write_bytes((ARCHIVE / (name + ".txt")).read_bytes())
    # Only the pure adapter and fake-port tests are materialized. Never
    # materialize or import the historical hardware-mutating harness here.
    env = dict(os.environ, PYTHONPATH=str(HERE))
    run = subprocess.run(
        [sys.executable, "-m", "unittest", "-v", "test_aps_direct_control"],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=15,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "Ran 4 tests" in run.stderr
