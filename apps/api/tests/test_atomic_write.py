import os

import pytest

from app.atomic_write import temp_beside, write_atomic


def test_writes_text_and_bytes_and_leaves_no_temp_file(tmp_path):
    path = tmp_path / "state.json"
    write_atomic(path, '{"a": "é"}')
    assert path.read_text(encoding="utf-8") == '{"a": "é"}'
    write_atomic(path, b"\x00\x01", fsync=True)
    assert path.read_bytes() == b"\x00\x01"
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_a_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text("old")

    def broken(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError):
        write_atomic(path, "new")
    assert path.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_temp_names_are_unique_and_removed(tmp_path):
    path = tmp_path / "chunks.json"
    with temp_beside(path) as a, temp_beside(path) as b:
        assert a != b and a.parent == b.parent == tmp_path and a.name.endswith(".tmp")
        a.write_text("x")
    assert not a.exists()
