"""Unit tests for `voice_store.VoiceStore` (no torch, network or HF).

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/kokoro/tests/test_voice_store.py

Packs are plain floats here: the store only needs `float * t` and `t + t`.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ENGINES = os.path.join(os.path.dirname(__file__), "..", "..")
sys.path.insert(0, ENGINES)

from common.backend import VoiceManagementError  # noqa: E402
from common.schemas import BlendComponent, Voice  # noqa: E402

# Load by path: the package name `kokoro` would clash with the real library.
_spec = importlib.util.spec_from_file_location(
    "voice_store_under_test", Path(ENGINES) / "kokoro" / "voice_store.py"
)
vs = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = vs
_spec.loader.exec_module(vs)

CATALOG = [
    Voice(id="af_heart", name="Heart", gender="female", language="en-US", language_label="American English"),
    Voice(id="af_bella", name="Bella", gender="female", language="en-US", language_label="American English"),
    Voice(id="bm_george", name="George", gender="male", language="en-GB", language_label="British English"),
    Voice(id="em_alex", name="Alex", gender="male", language="es", language_label="Spanish"),
    Voice(id="ef_dora", name="Dora", gender="female", language="es", language_label="Spanish"),
]
VALUES = {"af_heart": 1.0, "af_bella": 2.0, "bm_george": 4.0, "em_alex": 8.0, "ef_dora": 16.0}


class Env:
    def __init__(self, tmp_path: Path, cached: tuple[str, ...] = ()) -> None:
        self.src = tmp_path / "src"
        self.src.mkdir(exist_ok=True)
        for vid in VALUES:
            (self.src / f"{vid}.pt").write_text(str(VALUES[vid]))
        self.downloads: list[str] = []
        self.fail = False
        self.cached = set(cached)
        self.dir = tmp_path / "voices"

    def download(self, vid: str) -> Path:
        self.downloads.append(vid)
        if self.fail:
            raise OSError("network down")
        return self.src / f"{vid}.pt"

    def lookup(self, vid: str):
        return self.src / f"{vid}.pt" if vid in self.cached else None

    def store(self) -> "vs.VoiceStore":
        return vs.VoiceStore(
            self.dir, CATALOG, self.download,
            tensor_loader=lambda p: float(p.read_text()), cache_lookup=self.lookup,
        )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def test_default_dir_derivation(monkeypatch, tmp_path):
    monkeypatch.delenv("KOKORO_VOICES_DIR", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "models" / "hf"))
    assert vs.default_voices_dir() == tmp_path / "models" / "kokoro-voices"
    monkeypatch.setenv("KOKORO_VOICES_DIR", str(tmp_path / "x"))
    assert vs.default_voices_dir() == tmp_path / "x"


def test_every_preset_is_listed_as_installed(env):
    voices = env.store().list_voices()
    assert [v.id for v in voices] == list(VALUES)
    assert all(v.installed and not v.removable for v in voices)
    assert env.downloads == []


def test_install_is_idempotent(env):
    s = env.store()
    assert s.install("af_bella").installed and (env.dir / "af_bella.pt").is_file()
    s.install("af_bella")
    assert env.downloads == ["af_bella"]


def test_fetch_missing_gets_every_pack_once(env):
    s = env.store()
    s.ensure_default()
    s.fetch_missing()
    assert sorted(env.downloads) == sorted(VALUES)
    s.fetch_missing_in_background()
    s._fetcher.join(timeout=5)
    assert len(env.downloads) == len(VALUES)


def test_fetch_missing_stops_at_the_first_failure_and_can_be_retried(env):
    s = env.store()
    env.fail = True
    s.fetch_missing()
    assert len(env.downloads) == 1
    env.fail = False
    s.fetch_missing()
    assert all(s.has_pack(v) for v in VALUES)


def test_install_errors(env):
    s = env.store()
    with pytest.raises(VoiceManagementError) as e:
        s.install("nope")
    assert e.value.status_code == 404
    env.fail = True
    with pytest.raises(VoiceManagementError) as e:
        s.install("af_bella")
    assert e.value.status_code == 502
    assert not (env.dir / "af_bella.pt").exists()
    assert not [p for p in env.dir.iterdir() if p.name.endswith(".tmp")]


def test_delete_preset_409_and_unknown_404(env):
    s = env.store()
    for vid in ("af_heart", "af_bella"):
        with pytest.raises(VoiceManagementError) as e:
            s.delete(vid)
        assert e.value.status_code == 409
    with pytest.raises(VoiceManagementError) as e:
        s.delete("zz_nope")
    assert e.value.status_code == 404


def test_migration_copies_cached_once(tmp_path):
    env = Env(tmp_path, cached=("af_bella", "em_alex"))
    s = env.store()
    assert s.has_pack("af_bella") and s.has_pack("em_alex")
    assert not s.has_pack("bm_george")
    assert (env.dir / ".migrated").exists()


def test_blend_create_and_semantics(env):
    s = env.store()
    v = s.create_blend("Mix", [BlendComponent(voice="af_bella", weight=1),
                               BlendComponent(voice="bm_george", weight=3)])
    assert v.id.startswith("bm_blend_") and len(v.id) == len("bm_blend_") + 8
    assert v.name == "Mix" and v.installed and v.removable
    assert v.gender == "male" and v.language == "en-GB"
    assert v.description == "Blend: 25% Bella, 75% George"
    assert [round(c.weight, 4) for c in v.blend] == [0.25, 0.75]
    # components auto-installed
    assert s.has_pack("af_bella") and s.has_pack("bm_george")
    # listing: presets first, then blends
    assert s.list_voices()[-1].id == v.id
    assert s.pack(v.id) == pytest.approx(0.25 * 2.0 + 0.75 * 4.0)
    # persisted
    assert env.store().get(v.id) is not None


def test_blend_tie_uses_first_listed(env):
    v = env.store().create_blend("T", [BlendComponent(voice="em_alex", weight=1),
                                       BlendComponent(voice="af_bella", weight=1)])
    assert v.id.startswith("em_blend_")


@pytest.mark.parametrize(
    "name,comps",
    [
        ("", [("af_bella", 1), ("bm_george", 1)]),
        ("x" * 61, [("af_bella", 1), ("bm_george", 1)]),
        ("one", [("af_bella", 1)]),
        ("five", [(v, 1) for v in VALUES]),
        ("dup", [("af_bella", 1), ("af_bella", 1)]),
        ("zero", [("af_bella", 0), ("bm_george", 1)]),
        ("neg", [("af_bella", -1), ("bm_george", 1)]),
        ("nan", [("af_bella", float("nan")), ("bm_george", 1)]),
        ("inf", [("af_bella", float("inf")), ("bm_george", 1)]),
        ("huge", [("af_bella", 1e308), ("bm_george", 1e308)]),
        ("unknown", [("af_bella", 1), ("zz_x", 1)]),
    ],
)
def test_blend_validation_400(env, name, comps):
    with pytest.raises(VoiceManagementError) as e:
        env.store().create_blend(name, [BlendComponent(voice=v, weight=w) for v, w in comps])
    assert e.value.status_code == 400


def test_blend_of_blend_rejected_and_install_blend_400(env):
    s = env.store()
    b = s.create_blend("M", [BlendComponent(voice="af_bella", weight=1),
                             BlendComponent(voice="bm_george", weight=1)])
    with pytest.raises(VoiceManagementError) as e:
        s.create_blend("N", [BlendComponent(voice=b.id, weight=1), BlendComponent(voice="af_bella", weight=1)])
    assert e.value.status_code == 400
    with pytest.raises(VoiceManagementError) as e:
        s.install(b.id)
    assert e.value.status_code == 400


def test_delete_blend(env):
    s = env.store()
    b = s.create_blend("M", [BlendComponent(voice="af_bella", weight=1),
                             BlendComponent(voice="bm_george", weight=1)])
    s.delete(b.id)
    assert s.get(b.id) is None
    assert json.loads((env.dir / "blends.json").read_text()) == []
    with pytest.raises(VoiceManagementError) as e:
        s.pack(b.id)
    assert e.value.status_code == 404


def test_pack_downloads_a_voice_that_is_not_here_yet(env):
    s = env.store()
    assert s.pack("af_bella") == 2.0
    assert s.has_pack("af_bella")
    assert env.downloads == ["af_bella"]


def test_download_does_not_block_listing(env):
    """A slow download must not hold the store lock (it would freeze
    list_voices/pack, and with them all synthesis)."""
    import threading

    started, release = threading.Event(), threading.Event()
    real = env.download

    def slow(vid):
        started.set()
        assert release.wait(timeout=5)
        return real(vid)

    store = vs.VoiceStore(
        env.dir, CATALOG, slow, tensor_loader=lambda p: float(p.read_text()),
    )
    t = threading.Thread(target=lambda: store.install("af_bella"), daemon=True)
    t.start()
    assert started.wait(timeout=5)
    done = []
    lister = threading.Thread(target=lambda: done.append(store.list_voices()), daemon=True)
    lister.start()
    lister.join(timeout=2)
    assert done, "list_voices blocked behind a download"
    release.set()
    t.join(timeout=5)
    assert store.has_pack("af_bella")


def test_blends_named_after_their_voices_get_a_short_name(env):
    parts = [BlendComponent(voice="af_heart", weight=1), BlendComponent(voice="af_bella", weight=1)]
    store = env.store()
    ids = [store.create_blend(n, parts).id for n in ("Heart + Bella", "Blend 1", "Evening", "Heart + Bella")]
    again = env.store()  # the next start
    assert [again.get(i).name for i in ids] == ["Blend 2", "Blend 1", "Evening", "Blend 3"]
    assert again.get(ids[0]).description == "Blend: 50% Heart, 50% Bella"


def test_trying_a_blend_leaves_nothing_behind(env):
    store = env.store()
    parts = [BlendComponent(voice="af_heart", weight=1), BlendComponent(voice="af_bella", weight=1)]
    before = store.list_voices()
    tries = [store.create_blend("", parts, try_out=True).id for _ in range(5)]
    assert store.pack(tries[-1]) == 1.5 and tries[-1] not in store._packs
    assert store.list_voices() == before and not (env.dir / "blends.json").exists()
    with pytest.raises(VoiceManagementError):  # only the last few are kept
        store.pack(tries[0])
