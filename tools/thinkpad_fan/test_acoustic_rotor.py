import json

import acoustic_ingest as ingest
import duckdb
import numpy as np
from acoustic_high_duty import features


def test_rotor_peaks_follow_speed_and_preserve_high_band():
    rate = 48000
    t = np.arange(rate) / rate
    x = np.concatenate(
        [
            0.02 * np.sin(2 * np.pi * f * t)
            + 0.01 * np.sin(2 * np.pi * 4 * f * t)
            + 0.01 * np.sin(2 * np.pi * 9574 * t)
            for f in (20, 42, 84)
        ]
    )
    old = features(x, rate, 123, cover_tail=True)
    new = features(x, rate, 123, cover_tail=True, rotor_peaks=True)
    assert new["schema"] == 3
    for row, prior, f in zip(new["seconds"], old["seconds"], (20, 42, 84), strict=True):
        assert row[:2] == prior[:2]
        assert row[2][:3] == prior[2]
        peaks = row[2][3:]
        assert len(peaks) <= 8
        assert any(abs(p[0] - 4 * f) < 1.5 for p in peaks)
        if f >= 25:
            assert any(abs(p[0] - f) < 1.5 for p in peaks)


def test_silence_no_rotor_peaks_and_bounded_import(tmp_path):
    rate = 48000
    root = tmp_path / "acoustic-high-duty"
    root.mkdir()
    (tmp_path / "acoustic-import.enabled").touch()
    for stamp, rotor in ((123, False), (1000000123, True)):
        record = features(np.zeros(rate), rate, stamp, rotor_peaks=rotor)
        assert len(record["seconds"][0][2]) == 3
        (root / f"trace-{stamp}.json").write_text(json.dumps(record))
    with duckdb.connect() as c:
        assert ingest.import_optional(c, tmp_path) == (2, 0)
        assert ingest.import_optional(c, tmp_path) == (0, 0)
        assert c.execute("select schema_version,count(*) from acoustic_seconds group by 1 order by 1").fetchall() == [
            (2, 1),
            (3, 1),
        ]


def test_rotor_schema_bounds_and_immutable_version(tmp_path):
    import pytest

    (tmp_path / "acoustic-import.enabled").touch()
    root = tmp_path / "acoustic-high-duty"
    root.mkdir()
    path = root / "trace-123.json"
    rate = 48000
    t = np.arange(rate) / rate
    x = sum(0.005 * np.sin(2 * np.pi * f * t) for f in range(40, 440, 40))
    record = features(x, rate, 123, rotor_peaks=True)
    assert len(record["seconds"][0][2]) == 11
    path.write_text(json.dumps(record))
    with duckdb.connect() as c:
        assert ingest.import_optional(c, tmp_path) == (1, 0)
        assert c.execute("select len(tones) from acoustic_seconds").fetchone() == (11,)
        path.write_text(json.dumps(features(x, rate, 123)))
        assert ingest.import_optional(c, tmp_path) == (0, 1)
        assert c.execute("select schema_version from acoustic_seconds").fetchone() == (3,)
    for peak in ([1001, -60, 12], [50, -60, 7], [50, -141, 12]):
        record["seconds"][0][2][3] = peak
        path.write_text(json.dumps(record))
        with pytest.raises(ValueError):
            ingest.parse(path, 2)


def test_unrelated_single_tone_not_converted_to_rpm():
    rate = 48000
    t = np.arange(rate) / rate
    r = features(0.01 * np.sin(2 * np.pi * 60 * t), rate, 123, rotor_peaks=True)
    assert r["seconds"][0][2][3:][0][0] == 60
    assert "rpm" not in r
