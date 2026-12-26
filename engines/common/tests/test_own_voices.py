"""The user's own voices: described, cloned, at another pace, and Kitten's
blends; the endpoints, and VoxCPM2's text handling. No model is loaded.

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi --with httpx pytest engines/common/tests/test_own_voices.py
"""

from __future__ import annotations

import importlib.util
import sys
import wave
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

ENGINES = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ENGINES))

from common.backend import SynthResult, UnknownVoiceError, VoiceManagementError  # noqa: E402
from common.own_voices import MAX_TAKES, OwnVoiceStore  # noqa: E402
from common.audio import pcm16_to_wav_b64  # noqa: E402
from common.schemas import BlendComponent  # noqa: E402
from common.server import create_app  # noqa: E402


def _load(name):
    spec = importlib.util.spec_from_file_location(f"engine_{name}.engine", ENGINES / name / "engine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


voxcpm, zonos, kitten = _load("voxcpm"), _load("zonos"), _load("kitten")

TONE = (np.sin(np.arange(48000) / 20) * 9000).astype(np.int16)


def test_store_saves_a_take_as_a_voice_and_deletes_it(tmp_path):
    store = OwnVoiceStore(tmp_path / "v")
    assert store.list_voices() == []
    take = store.keep_take("an old man", "nl", TONE, 48000)
    voice = store.save_take(take, " Opa ")
    assert (voice.name, voice.language, voice.language_label, voice.made) == ("Opa", "nl", "Dutch", "design")
    assert voice.removable and voice.blend is None
    assert OwnVoiceStore(tmp_path / "v").list_voices() == [voice]  # survives a restart
    own = store.get(voice.id)
    clip = own.clip
    assert own.language == "nl" and clip.read_bytes()[:4] == b"RIFF"
    assert store.get(voice.id.replace("nl_", "de_")) is None
    assert store.delete(voice.id) and not store.delete(voice.id)
    assert store.list_voices() == [] and not clip.exists()


def test_store_keeps_the_last_takes_only(tmp_path):
    store = OwnVoiceStore(tmp_path)
    takes = [store.keep_take("d", "nl", TONE, 48000) for _ in range(MAX_TAKES + 1)]
    assert len(list((tmp_path / "takes").glob("*.wav"))) == MAX_TAKES
    with pytest.raises(VoiceManagementError) as gone:
        store.save_take(takes[0], "x")
    assert gone.value.status_code == 404
    store.save_take(takes[-1], "x")


@pytest.mark.parametrize("take", ["", "../x", "nope", "/etc/passwd"])
def test_store_refuses_ids_that_are_not_takes(tmp_path, take):
    with pytest.raises(VoiceManagementError) as e:
        OwnVoiceStore(tmp_path).save_take(take, "x")
    assert e.value.status_code == 404


def test_store_skips_a_damaged_voice(tmp_path):
    store = OwnVoiceStore(tmp_path)
    good = store.save_take(store.keep_take("d", "nl", TONE, 48000), "Good")
    (tmp_path / "design-00000000.json").write_text("{")
    (tmp_path / "design-11111111.json").write_text('{"description": "no clip", "language": "nl"}')
    assert store.list_voices() == [good]


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("No brackets here.", "No brackets here."),
        ("(He laughed.) Then he left.", "He laughed. Then he left."),
        ("(whispering) Do not open it.", "whispering, Do not open it."),
        ("He laughed (quietly) and left.", "He laughed, quietly, and left."),
        ("It rained (as always). She stayed.", "It rained, as always. She stayed."),
        ("It rained (as always), so she stayed.", "It rained, as always, so she stayed."),
        ("[He laughed.] Then he left.", "He laughed. Then he left."),
        ("\u201c(He laughed.) Yes.\u201d", "\u201cHe laughed. Yes.\u201d"),
        ("Book(s) she had read (twice)", "Books she had read, twice"),
        ("他（笑着）说：“好。”", "他，笑着，说：“好。”"),
        ("()", "()"),
    ],
)
def test_voxcpm_reads_what_is_in_brackets(text, said):
    assert voxcpm.speakable(text) == said


class _FakeModel(voxcpm.Backend):
    """VoxCPM2 without the model: records what it would be asked to say."""

    def load(self, cb):
        pass

    def _generate(self, text, code, seed, reference=None):
        self.calls.append((text, code, seed, reference))
        return SynthResult(audio=TONE, sample_rate=48000, words=None, seed=seed, language=code)

    def info(self):
        return super().info().model_copy(update={"timing_source": "none"})


@pytest.fixture
def backend(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    b = _FakeModel()
    b.calls = []
    return b


def test_voxcpm_design_endpoints(backend, tmp_path):
    c = TestClient(create_app(backend), base_url="http://127.0.0.1")
    assert "nl" in c.get("/info").json()["voice_design_languages"]
    bad = [{"description": "()", "language": "nl"}, {"description": "old man", "language": "en-GB"}]
    assert [c.post("/voices/designs/takes", json=b).status_code for b in bad] == [400, 400]

    r = c.post("/voices/designs/takes", json={"description": "old (very)\nman", "language": "nl"})
    assert r.status_code == 200, r.text
    text, code, seed, reference = [x for x in backend.calls if x[0].startswith("(")][0]
    assert text == "(old very man)" + voxcpm.DESIGN_TEXTS["nl"]
    assert code == "nl" and seed is not None and reference is None

    r = c.post("/voices/designs", json={"take_id": r.json()["take_id"], "name": "Opa"})
    assert r.status_code == 201
    voice = r.json()["id"]
    assert voice in [v["id"] for v in c.get("/voices").json()]
    assert c.post("/synthesize", json={"text": "Dag (daar).", "voice": voice}).status_code == 200
    text, code, _, reference = backend.calls[-1]
    assert (text, code) == ("Dag, daar.", "nl") and reference.parent == tmp_path / "voxcpm-voices"

    assert c.delete("/voices/en-US_narrator_f").status_code == 409
    assert c.delete(f"/voices/{voice}").status_code == 204
    assert c.delete(f"/voices/{voice}").status_code == 404


def test_design_texts_cover_the_languages_but_british():
    assert set(voxcpm.DESIGN_TEXTS) == set(voxcpm.LANGUAGES) - {"en-GB"}
    with pytest.raises(UnknownVoiceError):
        voxcpm.split_voice_id("nl_design-00000000")


def _clip(seconds):
    return pcm16_to_wav_b64(np.tile(TONE // 9, int(seconds)), 48000)


def test_clone_endpoint(backend):
    c = TestClient(create_app(backend), base_url="http://127.0.0.1")
    ok = {"name": "Me", "language": "en-GB", "audio_wav_b64": _clip(5)}
    for bad in ({"name": " "}, {"language": "xx"}, {"audio_wav_b64": "AAAA"}, {"audio_wav_b64": _clip(2)}):
        assert c.post("/voices/clones", json={**ok, **bad}).status_code == 400, bad
    r = c.post("/voices/clones", json=ok)
    assert r.status_code == 201, r.text
    assert (r.json()["made"], r.json()["language_label"]) == ("clone", "British English")
    assert c.post("/synthesize", json={"text": "Hello.", "voice": r.json()["id"]}).status_code == 200
    _, code, _, reference = backend.calls[-1]
    with wave.open(str(reference)) as w:
        peak = np.abs(np.frombuffer(w.readframes(w.getnframes()), np.int16)).max()
    assert code == "en-GB" and peak > 20000  # a quiet recording is made louder


def test_zonos_clone_and_pace(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    b = zonos.Backend()

    class Model:
        def embed_speaker(self, clip, rate):
            return torch.zeros(192)

    b._model = Model()
    assert b._speaker("es_Ximena") == ("es", {"voice": "Ximena"})
    _pace_checks(b)
    clone = b.clone_voice("Me", "nl", np.tile(TONE, 5), 48000)
    code, kwargs = b._speaker(clone.id)
    assert code == "nl" and list(kwargs) == ["speaker_embedding"]


def _pace_checks(b):
    slow = b.pace_voice("Bedtime", "en-US_Wyatt", "slow")
    assert (slow.name, slow.made, slow.gender, slow.description) == ("Bedtime", "pace", "male", "Wyatt, slow")
    assert b._speaker(slow.id) == ("en-US", {"voice": "Wyatt", "condition_values": {"speaking_rate": 11}})
    for voice, status in ((slow.id, 400), ("ko_Minjun", 400), ("en-US_nobody", 404)):
        with pytest.raises(VoiceManagementError) as e:
            b.pace_voice("x", voice, "slow")
        assert e.value.status_code == status


def test_zonos_pace_and_deleting(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    b = zonos.Backend()
    _pace_checks(b)
    clone = b.clone_voice("Me", "nl", np.tile(TONE, 5), 48000)
    calm = b.pace_voice("Calm me", clone.id, "calm")
    with pytest.raises(VoiceManagementError) as e:
        b.delete_voice(clone.id)  # still used
    assert e.value.status_code == 409 and "Calm me" in e.value.detail
    b.delete_voice(calm.id)
    b.delete_voice(clone.id)
    assert [v.name for v in b.voices() if v.made] == ["Bedtime"]


def test_kitten_blends(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    b = kitten.Backend()
    voices = {
        "en": [{"name": "Grace", "key": "grace", "description": "(female)"}],
        "nl": [{"name": "Daan", "key": "daan", "description": "Male 1"}],
    }
    b._config = {"voices": voices, "languages": {k: {"voices": f"{k}.npz"} for k in voices}}

    class Model:
        config = b._config
        _voices = {k: list(v) for k, v in voices.items()}
        _packs = {"en.npz": {"grace": np.full(3, 1.0)}, "nl.npz": {"daan": np.full(3, 5.0)}}

        def _pack(self, lang, key):
            return self._packs[f"{lang}.npz"][key]

    b._model = Model()
    blend = b.create_blend("Mix", [BlendComponent(voice="en_grace", weight=1), BlendComponent(voice="nl_daan", weight=3)])
    assert blend.id.startswith("nl_blend_") and blend.description == "Blend: 25% Grace, 75% Daan"
    assert blend in b.voices() and blend.made == "blend"
    key = b._blended(blend.id)
    assert b._blended(blend.id) == key and len(Model._voices["nl"]) == 2
    assert b._model._pack("nl", key).tolist() == [4.0, 4.0, 4.0]
    mix = [BlendComponent(voice="en_grace", weight=1), BlendComponent(voice="nl_daan", weight=1)]
    for _ in range(3):  # only listened to: the model keeps the last one
        tried = b.create_blend("", mix, try_out=True)
        b._blended(tried.id)
    assert [v["key"] for v in Model._voices["en"]] == ["grace", tried.id.partition("_")[2]]
    assert tried not in b.voices()
    b.delete_voice(blend.id)
    assert b._blended(blend.id) is None
    with pytest.raises(UnknownVoiceError):
        b.synth("Hi.", blend.id)
    with pytest.raises(VoiceManagementError) as e:
        b.delete_voice("en_grace")
    assert e.value.status_code == 409


def test_trying_a_clone_and_a_pace_leaves_no_voice(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    b = zonos.Backend()
    before = b.voices()
    clone = b.clone_voice("", "nl", np.tile(TONE, 5), 48000, try_out=True)
    own = b._own.get(clone.id)
    assert own.kind == "clone" and own.language == "nl" and own.clip.is_file()
    pace = b.pace_voice("", "en-US_Wyatt", "fast", try_out=True)
    assert b._speaker(pace.id) == ("en-US", {"voice": "Wyatt", "condition_values": {"speaking_rate": 20}})
    assert b.voices() == before
    with pytest.raises(UnknownVoiceError):
        b.delete_voice(clone.id)
