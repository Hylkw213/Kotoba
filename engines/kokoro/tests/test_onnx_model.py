"""The ONNX runtime option (onnx_model.py, the default on a CPU): provider
choice, durations, input ids, threads, and the engine's dispatch to it.
No onnxruntime or model needed; run like the other engine tests:

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi pytest engines/kokoro/tests
"""

import contextlib
import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from kokoro import onnx_model as om


def test_runtime_from_env():
    # ONNX on a CPU, PyTorch on a GPU ("cuda", also ENGINE_DEVICE's default)
    assert om.runtime_from_env({"ENGINE_DEVICE": "cpu"}) == ("onnx", False)
    assert om.runtime_from_env({"ENGINE_DEVICE": "cuda"}) == ("torch", False)
    assert om.runtime_from_env({}) == ("torch", False)
    # ... unless asked otherwise
    assert om.runtime_from_env({"KOKORO_RUNTIME": "ONNX "}) == ("onnx", True)
    assert om.runtime_from_env({"KOKORO_RUNTIME": "torch", "ENGINE_DEVICE": "cpu"}) == ("torch", True)
    assert om.runtime_from_env({"KOKORO_RUNTIME": "tensorrt", "ENGINE_DEVICE": "cpu"}) == ("onnx", False)


def test_variant_file():
    assert om.variant_file({}) == "onnx/model.onnx"
    assert om.variant_file({"KOKORO_ONNX_MODEL": "quantized"}) == "onnx/model_quantized.onnx"
    assert om.variant_file({"KOKORO_ONNX_MODEL": "q4"}) == "onnx/model.onnx"


def test_choose_providers_keeps_order_drops_missing_and_ends_on_cpu():
    have = ["VitisAIExecutionProvider", "OpenVINOExecutionProvider", "CPUExecutionProvider"]
    assert om.choose_providers(None, have) == ["CPUExecutionProvider"]
    assert om.choose_providers("OpenVINOExecutionProvider, VitisAIExecutionProvider", have) == [
        "OpenVINOExecutionProvider",
        "VitisAIExecutionProvider",
        "CPUExecutionProvider",
    ]
    # Not in this onnxruntime build: skipped, CPU still there.
    assert om.choose_providers("DmlExecutionProvider", have) == ["CPUExecutionProvider"]
    assert om.choose_providers("CPUExecutionProvider,VitisAIExecutionProvider", have) == [
        "VitisAIExecutionProvider",
        "CPUExecutionProvider",
    ]


def test_device_label():
    assert om.device_label(["VitisAIExecutionProvider", "CPUExecutionProvider"]) == "onnx:npu-amd"
    assert om.device_label(["CPUExecutionProvider"]) == "cpu"  # what the api looks for
    assert om.device_label(["SomeNewExecutionProvider"]) == "onnx:SomeNewExecutionProvider"


def test_round_durations_matches_kmodel():
    # KModel: round(duration).clamp(min=1).long()
    out = om.round_durations(np.array([[14.29, 2.76, 0.2, 3.5, 2.5]], dtype=np.float32))
    assert out.dtype == np.int64
    assert out.tolist() == [14, 3, 1, 4, 2]  # numpy rounds half to even, like torch.round


def test_phoneme_ids_pads_and_skips_unknown():
    vocab = {"a": 5, "b": 7}
    assert om.phoneme_ids("ab?a", vocab, 512).tolist() == [[0, 5, 7, 5, 0]]
    with pytest.raises(ValueError):
        om.phoneme_ids("a" * 511, vocab, 512)


def test_physical_cores_from_sysfs(tmp_path):
    for cpu, sib in [(0, "0,8"), (8, "0,8"), (1, "1,9"), (9, "1,9")]:
        d = tmp_path / f"cpu{cpu}" / "topology"
        d.mkdir(parents=True)
        (d / "thread_siblings_list").write_text(sib + "\n")
    assert om.physical_cores(tmp_path) == 2
    assert om.physical_cores(tmp_path / "missing", cpu_count=16) == 8
    assert om.physical_cores(tmp_path / "missing", cpu_count=1) == 1


def test_thread_count_override():
    assert om.thread_count({"KOKORO_ONNX_THREADS": "3"}) == 3
    assert om.thread_count({"KOKORO_ONNX_THREADS": "zero"}) >= 1


def test_backend_infers_through_onnx_when_loaded(monkeypatch):
    monkeypatch.setenv("KOKORO_RUNTIME", "onnx")
    from kokoro import engine as eng

    b = eng.Backend()
    assert b._runtime == "onnx"
    seen = {}

    class FakeOnnx:
        device = "onnx:cpu"

        def run(self, phonemes, ref_s, speed):
            seen.update(phonemes=phonemes, ref=ref_s, speed=speed)
            return om.OnnxOutput(audio=np.zeros(240, np.float32), pred_dur=np.array([1, 2, 1], np.int64))

    b._onnx = FakeOnnx()
    pack = np.arange(510 * 256, dtype=np.float32).reshape(510, 1, 256)
    audio, pred_dur = b._infer("abc", pack, 1.2)
    assert audio.shape == (240,)
    assert pred_dur.tolist() == [1, 2, 1]
    # The style row for a 3-phoneme input, as KPipeline.infer picks it.
    assert np.array_equal(seen["ref"], pack[2])
    assert seen["speed"] == 1.2
    b.unload()
    assert b._onnx is None


def _failing_onnx(monkeypatch, *, torch_ready: bool, **env):
    """A backend whose ONNX model can't be downloaded."""
    from kokoro import engine as eng

    monkeypatch.delenv("KOKORO_RUNTIME", raising=False)
    monkeypatch.setenv("ENGINE_DEVICE", "cpu")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    tries = []

    def no_network(env, progress_cb):
        tries.append(1)
        raise OSError("offline")

    class FakeModel:
        def modules(self):
            return []

    fake_torch = type(sys)("torch")
    fake_torch.nn = type("nn", (), {"LSTM": type("LSTM", (), {})})
    fake_torch.cuda = type("cuda", (), {"is_available": staticmethod(lambda: False)})
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr(eng, "_load_onnx", no_network)
    monkeypatch.setattr(eng, "_torch_model_ready", lambda: torch_ready)
    monkeypatch.setattr(eng, "_load_model", lambda device, progress_cb: FakeModel())
    monkeypatch.setattr(eng.Backend, "_load_frontend_and_voice", lambda self, cb: None)
    return eng.Backend(), tries


def test_without_the_onnx_model_an_older_install_keeps_speaking(monkeypatch):
    b, tries = _failing_onnx(monkeypatch, torch_ready=True)
    b.load(lambda *a: None)
    assert b._kmodel is not None and b._onnx is None
    assert b.device == "cpu"
    # Not tried again at every load (the engine unloads when idle).
    b.unload()
    b.load(lambda *a: None)
    assert len(tries) == 1


def test_without_any_model_loading_says_why(monkeypatch):
    b, _ = _failing_onnx(monkeypatch, torch_ready=False)
    with pytest.raises(OSError, match="offline"):
        b.load(lambda *a: None)


def test_an_onnx_runtime_that_was_asked_for_is_not_replaced(monkeypatch):
    b, _ = _failing_onnx(monkeypatch, torch_ready=True, KOKORO_RUNTIME="onnx")
    with pytest.raises(OSError, match="offline"):
        b.load(lambda *a: None)


def test_the_api_knows_the_same_models():
    """`engines.yaml` names what Settings counts as Kokoro's disk use."""
    from kokoro import engine as eng

    root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
    with open(os.path.join(root, "apps", "api", "app", "engines.yaml")) as f:
        catalog = f.read()
    for repo, revision in ((eng.REPO_ID, eng.REVISION), (om.ONNX_REPO_ID, om.ONNX_REVISION)):
        assert f"{{repo: {repo}, revision: {revision}}}" in catalog


def test_run_matches_torchs_loudness_and_gives_memory_back(monkeypatch):
    class Options:
        def __init__(self):
            self.entries = {}

        def add_run_config_entry(self, key, value):
            self.entries[key] = value

    class Session:
        def __init__(self, *args, **kwargs):
            pass

        def get_providers(self):
            return ["CPUExecutionProvider"]

        def run(self, outputs, inputs, options):
            assert options.entries == {"memory.enable_memory_arena_shrinkage": "cpu:0"}
            assert inputs["input_ids"].tolist() == [[0, 5, 0]]
            return np.array([[1.44, -0.72]], np.float32), np.array([[1.0, 2.0, 1.0]], np.float32)

    ort = type(sys)("onnxruntime")
    ort.SessionOptions, ort.RunOptions, ort.InferenceSession = Options, Options, Session
    ort.GraphOptimizationLevel = type("G", (), {"ORT_ENABLE_ALL": 99})
    ort.get_available_providers = lambda: ["CPUExecutionProvider"]
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    out = om.OnnxKokoro("m.onnx", {"a": 5}, 512).run("a", np.zeros((1, 256)), 1.0)
    assert out.audio.dtype == np.float32
    assert out.audio.tolist() == pytest.approx([1.0, -0.5])
    assert out.pred_dur.tolist() == [1, 2, 1]


def test_the_old_torch_model_is_removed_only_from_the_apps_own_cache(monkeypatch, tmp_path):
    from huggingface_hub import constants

    from kokoro import engine as eng

    repo = tmp_path / f"models--{eng.REPO_ID.replace('/', '--')}"
    snap = repo / "snapshots" / eng.REVISION
    snap.mkdir(parents=True)
    (repo / "blobs").mkdir()
    (repo / "blobs" / "w").write_bytes(b"w")
    (repo / "blobs" / "c").write_bytes(b"c")
    (snap / eng.MODEL_FILE).symlink_to("../../blobs/w")
    (snap / "config.json").symlink_to("../../blobs/c")
    monkeypatch.setattr(constants, "HF_HUB_CACHE", str(tmp_path))
    monkeypatch.setattr("huggingface_hub.file_download.HF_HUB_CACHE", str(tmp_path), raising=False)
    monkeypatch.setattr(eng.importlib.util, "find_spec", lambda name: None)

    monkeypatch.delenv("KOTOBA_OWN_MODELS", raising=False)
    eng._remove_torch_model()
    assert (snap / eng.MODEL_FILE).exists()

    monkeypatch.setenv("KOTOBA_OWN_MODELS", "1")
    eng._remove_torch_model()
    assert not (snap / eng.MODEL_FILE).is_symlink() and not (repo / "blobs" / "w").exists()
    assert (snap / "config.json").read_bytes() == b"c"
    eng._remove_torch_model()  # nothing left: no error


def test_the_model_config_is_read_as_utf8(monkeypatch, tmp_path):
    """Its vocabulary is IPA; Windows' default encoding can't read it (#119)."""
    import huggingface_hub
    from common import hf_download

    from kokoro import engine as eng

    config = tmp_path / "config.json"
    config.write_text('{"vocab": {"\u201d": 1, "\u02a4": 2}}', encoding="utf-8")
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", lambda **kw: str(config))
    encodings = []
    real = eng.Path.read_text
    monkeypatch.setattr(eng.Path, "read_text", lambda self, encoding=None, errors=None: encodings.append(encoding) or real(self, encoding, errors))
    monkeypatch.setattr(hf_download, "snapshot", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("enough")))
    monkeypatch.setattr(eng, "snapshot", hf_download.snapshot)
    with contextlib.suppress(Exception):
        eng._load_onnx({}, lambda *a, **k: None)
    assert encodings and set(encodings) == {"utf-8"}
