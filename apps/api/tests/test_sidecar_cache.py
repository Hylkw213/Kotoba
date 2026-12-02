"""The sidecar-fields cache behind `audio_store.status()` evicts least
recently used entries instead of clearing outright when full (a library
bigger than the cap made every readiness check cold again)."""

import json

from app.services import audio_store


def _sidecar(tmp_path, n: int):
    p = tmp_path / f"c{n}.json"
    p.write_text(json.dumps({"text_hash": f"h{n}", "derived_from": None}))
    return p


def test_full_cache_evicts_oldest_not_everything(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_store, "_SIDECAR_FIELD_CACHE_MAX", 3)
    monkeypatch.setattr(audio_store, "_SIDECAR_FIELD_CACHE", type(audio_store._SIDECAR_FIELD_CACHE)())
    paths = [_sidecar(tmp_path, n) for n in range(4)]
    for p in paths[:3]:
        assert audio_store._sidecar_fields(p, p.stat())["text_hash"] == p.stem.replace("c", "h")
    # Touch c0 so c1 is the least recently used one.
    audio_store._sidecar_fields(paths[0], paths[0].stat())
    audio_store._sidecar_fields(paths[3], paths[3].stat())
    cached = {k[0] for k in audio_store._SIDECAR_FIELD_CACHE}
    assert cached == {str(paths[0]), str(paths[2]), str(paths[3])}


def test_cached_answer_needs_no_read(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_store, "_SIDECAR_FIELD_CACHE", type(audio_store._SIDECAR_FIELD_CACHE)())
    p = _sidecar(tmp_path, 7)
    st = p.stat()
    assert audio_store._sidecar_fields(p, st) == {"text_hash": "h7", "derived_from": None}
    p.unlink()  # a cache hit must not touch the file
    assert audio_store._sidecar_fields(p, st) == {"text_hash": "h7", "derived_from": None}
