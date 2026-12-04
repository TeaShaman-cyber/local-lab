import gzip
import hashlib
from pathlib import Path

import etl_archive as a
import pytest


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def fixture(tmp_path):
    p = tmp_path / "hardware.etl"
    raw = b"ETL identity " * 2048
    p.write_bytes(raw)
    (tmp_path / "anchors.json").write_text("[]")
    return p, raw


def test_verified_reversible_pack(tmp_path):
    p, raw = fixture(tmp_path)
    packed = a.pack_trace(tmp_path, digest(raw), len(raw), replace=True)
    assert packed < len(raw)
    assert not p.exists()
    assert a.read_trace(tmp_path) == raw
    with a.decoder_path(tmp_path, digest(raw)) as path:
        assert Path(path).read_bytes() == raw
    assert a.restore_trace(tmp_path, digest(raw)) == len(raw)
    assert p.read_bytes() == raw
    assert not (tmp_path / "hardware.etl.gz").exists()


def test_wrong_receipt_leaves_original(tmp_path):
    p, raw = fixture(tmp_path)
    with pytest.raises(ValueError, match="receipt"):
        a.pack_trace(tmp_path, "0"*64, len(raw), replace=True)
    assert p.read_bytes() == raw
    assert not (tmp_path / "hardware.etl.gz").exists()


def test_default_keeps_original(tmp_path):
    p, raw = fixture(tmp_path)
    a.pack_trace(tmp_path, digest(raw), len(raw))
    assert p.read_bytes() == raw
    assert a.read_trace(tmp_path) == raw


def test_conflicting_pair_rejected(tmp_path):
    p, raw = fixture(tmp_path)
    (tmp_path / "hardware.etl.gz").write_bytes(gzip.compress(b"different"))
    with pytest.raises(ValueError, match="conflicting"):
        a.read_trace(tmp_path)
    with pytest.raises(ValueError):
        a.pack_trace(tmp_path, digest(raw), len(raw), replace=True)
    assert p.read_bytes() == raw


def test_bounded_decompression(tmp_path, monkeypatch):
    (tmp_path / "hardware.etl.gz").write_bytes(gzip.compress(b"x"*100))
    monkeypatch.setattr(a, "MAX_RAW", 99)
    with pytest.raises(ValueError, match="input bound"):
        a.read_trace(tmp_path)


def test_failed_publication_leaves_original(tmp_path, monkeypatch):
    p, raw = fixture(tmp_path)
    def fail(*args):
        raise OSError("publication failed")
    monkeypatch.setattr(a.os, "replace", fail)
    with pytest.raises(OSError):
        a.pack_trace(tmp_path, digest(raw), len(raw), replace=True)
    assert p.read_bytes() == raw


def test_archive_requires_completed_capture(tmp_path):
    p, raw = fixture(tmp_path)
    (tmp_path / "anchors.json").unlink()
    with pytest.raises(ValueError, match="completed"):
        a.pack_trace(tmp_path, digest(raw), len(raw), replace=True)
    assert p.exists()


def test_catalog_only_selects_verified_completed_raw(tmp_path):
    base=tmp_path/"etl"
    base.mkdir()
    receipts={}
    for i in range(3):
        folder=base/f"segment-{i}"
        folder.mkdir()
        path,raw=fixture(folder)
        raw+=bytes([i])
        path.write_bytes(raw)
        if i!=1:
            receipts[digest(raw)]=len(raw)
        if i==2:
            (folder/"anchors.json").unlink()
    result=a.pack_completed(tmp_path,receipts,3,replace=True)
    assert result["count"]==1
    assert result["original_bytes"]>result["packed_bytes"]
    assert (base/"segment-0"/a.PACKED).is_file()
    assert (base/"segment-1"/a.RAW).is_file()
    assert (base/"segment-2"/a.RAW).is_file()


def test_committed_receipts_reject_conflicting_sizes(monkeypatch):
    import cpu_pg
    monkeypatch.setattr(cpu_pg,"psql",lambda *a,**kw:b'[["sha",1],["sha",2]]')
    with pytest.raises(ValueError,match="conflicting"):
        a.committed_receipts()
    monkeypatch.setattr(cpu_pg,"psql",lambda *a,**kw:b'[["sha",1]]')
    assert a.committed_receipts()=={"sha":1}


def test_decoder_rejects_mismatched_sha(tmp_path):
    fixture(tmp_path)
    with pytest.raises(ValueError,match="identity"):
        with a.decoder_path(tmp_path,"0"*64):
            pytest.fail("unexpected decoder path")
