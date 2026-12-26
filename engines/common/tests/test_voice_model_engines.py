"""Voice catalogs of the Kitten, Zonos and VoxCPM2 engines (ADR 0038), and
that every voice id they list resolves back. No model is loaded.

Run from the repo root:
    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        pytest engines/common/tests/test_voice_model_engines.py
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

import pytest

ENGINES = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ENGINES))

from common import spoken_words  # noqa: E402
from common.backend import UnknownVoiceError  # noqa: E402


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"engine_{name}.engine", ENGINES / name / "engine.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


kitten = _load("kitten")
zonos = _load("zonos")
voxcpm = _load("voxcpm")

KITTEN_CONFIG = {
    "voices": {
        "en": [
            {"name": "Grace", "key": "grace", "description": "Soothing nurse (female)"},
            {"name": "Otis", "key": "otis", "description": "Rumbling blues musician (male)"},
        ],
        "nl": [
            {"name": "Sanne", "key": "sanne", "description": "Female 1"},
            {"name": "Daan", "key": "daan", "description": "Male 1"},
            {"name": "Grace", "key": "grace", "description": "Soothing nurse (female)"},
        ],
        "ja": [{"name": "Yuki", "key": "yuki", "description": "Female 1"}],
    }
}


def test_kitten_catalog_lists_each_language_with_its_own_voices():
    voices = kitten.catalog(KITTEN_CONFIG)
    ids = [v.id for v in voices]
    assert ids == ["en_grace", "en_otis", "nl_sanne", "nl_daan"]  # no English voice under Dutch, no Japanese
    sanne = voices[2]
    assert (sanne.language, sanne.language_label, sanne.gender) == ("nl", "Dutch", "female")
    assert voices[0].description == "Soothing nurse (female)"
    assert sanne.description is None  # "Female 1" says nothing
    for v in voices:
        lang, key = kitten.split_voice_id(v.id)
        assert lang in kitten.LANGUAGES and key
    with pytest.raises(UnknownVoiceError):
        kitten.split_voice_id("ja_yuki")


def test_kitten_info_is_native():
    assert kitten.Backend().info().timing_source == "native"


def test_kitten_words_are_divided_over_the_chunks_it_speaks():
    T = spoken_words.Token
    tokens = [T("Hallo", "halo"), T("daar", "dar", ""), T(".", "."), T("1999", "nen ten")]
    a, b = kitten.per_chunk(tokens, ["halo dar. nen", "ten"])
    assert [(t.text, t.phonemes, t.whitespace) for t in a] == [
        ("Hallo", "halo", " "), ("daar", "dar", ""), (".", ".", " "), ("1999", "nen", ""),
    ]
    assert [(t.text, t.phonemes) for t in b] == [("", "ten")]


def test_zonos_languages_without_a_preset_get_native_voices():
    voices = zonos.catalog()
    dutch = [v for v in voices if v.language == "nl"]
    assert [(v.name, v.gender) for v in dutch] == [("Femke", "female"), ("Joris", "male")]
    spanish = [v.name for v in voices if v.language == "es"]
    assert spanish == ["Ximena", "Rodrigo"]
    assert [v.name for v in voices if v.language == "zh"] == ["Meilin", "Haoran"]
    for v in voices:
        code, name = zonos.split_voice_id(v.id)
        assert code == v.language and name == v.name
    # Every language has its own voices: no English preset reads another language.
    english = {n for code in ("en-US", "en-GB") for n, _, _ in zonos.PRESETS[code]}
    assert not [v.id for v in voices if not v.language.startswith("en") and v.name in english]
    assert set(zonos.LANGUAGES) == set(zonos.PRESETS) | set(zonos.NATIVE)
    with pytest.raises(UnknownVoiceError):
        zonos.split_voice_id("es_Savannah")  # Spanish never had English voices
    assert zonos.DEFAULT_VOICE in {v.id for v in voices}


def test_zonos_old_english_voice_ids_mean_the_native_voice():
    assert zonos.split_voice_id("uk_Savannah") == ("uk", "Oksana")
    assert zonos.split_voice_id("uk_Imogen") == ("uk", "Oksana")
    assert zonos.split_voice_id("tr_Wyatt") == ("tr", "Emre")
    assert zonos.split_voice_id("nl_Rupert") == ("nl", "Joris")
    assert zonos.split_voice_id("en-US_Savannah") == ("en-US", "Savannah")


def test_zonos_native_voices_have_codes():
    codes = zonos.native_codes()
    want = {f"{code}_{name}" for code, voices in zonos.NATIVE.items() for name, _, _ in voices}
    assert set(codes) == want
    for key, c in codes.items():
        assert c.ndim == 2 and c.shape[1] == 10, key
        assert 75 <= len(c) <= 900, key  # 5 to 60 s at 15 frames a second
        assert 0 <= c.min() and c.max() < 4096, key


def test_voxcpm_catalog_and_clips():
    voices = voxcpm.catalog()
    assert {v.language for v in voices} == set(voxcpm.LANGUAGES)
    for code in voxcpm.LANGUAGES:
        for clip, *_ in voxcpm.clips_for(code):
            assert (voxcpm.VOICES_DIR / f"{clip}.flac").is_file()
    # British English has its own clips: the model keeps a clip's accent.
    gb = {v.id: v.name for v in voices if v.language == "en-GB"}
    assert gb == {"en-GB_narrator_f_gb": "Emma", "en-GB_narrator_m_gb": "George"}
    assert voxcpm.split_voice_id("en-GB_narrator_f_gb") == ("en-GB", "narrator_f_gb")
    for v in voices:
        voxcpm.split_voice_id(v.id)
    assert voxcpm.DEFAULT_VOICE in {v.id for v in voices}
    with pytest.raises(UnknownVoiceError):
        voxcpm.split_voice_id("nl_someone")
    with pytest.raises(UnknownVoiceError):
        voxcpm.split_voice_id("en-GB_narrator_f")  # the American clip isn't British


def test_voxcpm_refuses_the_cpu():
    torch = pytest.importorskip("torch")
    del torch
    os.environ["ENGINE_DEVICE"] = "cpu"
    try:
        with pytest.raises(voxcpm.GpuRequiredError):
            voxcpm.Backend().load(lambda *_: None)
    finally:
        os.environ.pop("ENGINE_DEVICE", None)


def test_voxcpm_torchaudio_stub_fails_loudly():
    stub = voxcpm._torchaudio_stub()
    with pytest.raises(RuntimeError):
        stub.load("x.wav")
