"""The ONNX runtime option (onnx_model.py, the default on a CPU): provider
choice, durations, input ids, threads, and the engine's dispatch to it.
No onnxruntime or model needed; run like the other engine tests:

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi pytest engines/kokoro/tests
"""

import contextlib
import os
import sys
import threading
import time
import types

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
        device = "cpu"

        def modules(self):
            return []

    fake_torch = type(sys)("torch")
    fake_torch.nn = type("nn", (), {"LSTM": type("LSTM", (), {})})
    fake_torch.cuda = type("cuda", (), {"is_available": staticmethod(lambda: False)})
    fake_torch.version = type("version", (), {"hip": None})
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


def _cpu_first(monkeypatch, *, onnx_ready: bool):
    """A backend that starts on the CPU when the ONNX model is there, and what
    it did to load a model on the graphics card, in order."""
    from kokoro import engine as eng

    monkeypatch.delenv("KOKORO_RUNTIME", raising=False)
    monkeypatch.setenv("ENGINE_DEVICE", "cuda")
    monkeypatch.setenv("KOTOBA_CPU_FIRST", "1")
    did = []

    class FakeModel:
        device = "cuda:0"

        def modules(self):
            return []

    fake_torch = type(sys)("torch")
    fake_torch.nn = type("nn", (), {"LSTM": type("LSTM", (), {})})
    fake_torch.cuda = type("cuda", (), {"is_available": staticmethod(lambda: True), "empty_cache": staticmethod(lambda: None)})
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setattr(eng, "_onnx_model_ready", lambda env: onnx_ready)
    monkeypatch.setattr(eng, "_fetch_onnx_in_background", lambda env, done: None)
    monkeypatch.setattr(eng, "_load_onnx", lambda env, cb: type("Onnx", (), {"device": "cpu"})())
    monkeypatch.setattr(eng, "_load_model", lambda device, cb: did.append("model") or FakeModel())
    monkeypatch.setattr(eng.rocm, "use_standard_attention", lambda: did.append("attention"))
    monkeypatch.setattr(eng.Backend, "_load_frontend_and_voice", lambda self, cb: None)
    return eng.Backend(), did


def test_unloaded_it_says_cpu_only_when_it_starts_there(monkeypatch):
    """The api makes room on the graphics card by it."""
    b, _ = _cpu_first(monkeypatch, onnx_ready=False)
    b.load(lambda *a: None)
    assert b.device == "cuda"
    b.unload()
    assert (b.device, b.cpu_first()) == ("cuda", False)

    b, _ = _cpu_first(monkeypatch, onnx_ready=True)
    b.load(lambda *a: None)
    b._onnx, b._kmodel, b.device = None, object(), "cuda"  # it moved to the card
    b.unload()
    assert (b.device, b.cpu_first()) == ("cpu", True)


def test_a_failed_start_on_the_cpu_goes_to_the_graphics_card_next_time(monkeypatch):
    """With standard attention: the server leaves it out for a start on the CPU."""
    from kokoro import engine as eng

    b, did = _cpu_first(monkeypatch, onnx_ready=True)
    b.load(lambda *a: None)
    assert did == [] and b.device == "cpu"
    b.unload()

    def broken(env, progress_cb):
        raise OSError("a damaged file")

    monkeypatch.setattr(eng, "_load_onnx", broken)
    for _ in range(2):  # after an unload the CPU gets another chance
        did.clear()
        with pytest.raises(OSError):
            b.load(lambda *a: None)
        assert b.cpu_start_failed()
        assert did == [] and (b.device, b.cpu_first()) == ("cuda", False), "the api makes room for it first"
        b.load(lambda *a: None)
        assert did == ["attention", "model"] and b.device == "cuda" and not b.cpu_first()
        b.unload()


def test_without_room_on_the_card_the_cpu_is_tried_again_later(monkeypatch):
    """The api doesn't load it while the graphics card is full, unless it says
    that it starts on the CPU."""
    from kokoro import engine as eng

    b, did = _cpu_first(monkeypatch, onnx_ready=True)
    now, load_onnx = [1000.0], eng._load_onnx
    monkeypatch.setattr(eng, "time", types.SimpleNamespace(monotonic=lambda: now[0]))

    def no_memory(env, progress_cb):
        raise MemoryError("bad allocation")

    def fails() -> None:
        with pytest.raises(MemoryError):
            b.load(lambda *a: None)
        assert b.cpu_start_failed() and (b.device, b.cpu_first()) == ("cuda", False)

    monkeypatch.setattr(eng, "_load_onnx", no_memory)
    fails()
    now[0] += eng.CPU_RETRY_S - 1
    assert not b.cpu_first(), "a damaged file would fail again and again"
    now[0] += 1
    assert b.cpu_first() and b.device == "cpu"
    fails()
    assert not b.cpu_first(), "as long again"

    # With room it goes to the card as before, and stays there.
    b.load(lambda *a: None)
    now[0] += 2 * eng.CPU_RETRY_S
    assert did == ["attention", "model"] and (b.device, b.cpu_first()) == ("cuda", False)
    b.unload()

    # The card failed too: nothing was loaded, so the CPU gets its turn.
    fails()
    load_model = eng._load_model
    monkeypatch.setattr(eng, "_load_model", no_memory)
    with pytest.raises(MemoryError):
        b.load(lambda *a: None)
    now[0] += eng.CPU_RETRY_S
    assert b.cpu_first()
    fails()

    # Not while it loads on the card.
    def meanwhile(device, progress_cb):
        now[0] += eng.CPU_RETRY_S
        assert not b.cpu_first()
        return load_model(device, progress_cb)

    monkeypatch.setattr(eng, "_load_model", meanwhile)
    b.load(lambda *a: None)
    assert (b.device, b.cpu_first()) == ("cuda", False)
    b.unload()

    monkeypatch.setattr(eng, "_load_onnx", load_onnx)
    b.load(lambda *a: None)
    now[0] += eng.CPU_RETRY_S
    assert (b.device, b.cpu_first()) == ("cpu", True)


def _server(monkeypatch, b):
    """The backend behind the real server, and what its /health says after a load."""
    from fastapi.testclient import TestClient

    from common.server import create_app

    monkeypatch.setattr(b, "downloaded", lambda: True)  # looks for the real torch
    c = TestClient(create_app(b), base_url="http://127.0.0.1")

    def load() -> dict:
        c.post("/load")
        for _ in range(500):
            if (health := c.get("/health").json())["status"] != "loading":
                return health
            time.sleep(0.01)
        raise AssertionError("still loading")

    return c, load


def test_first_words_that_fail_on_the_card_free_it_and_leave_the_cpu(monkeypatch):
    """The model was there, so it never tried the CPU again, and the graphics
    card's memory stayed taken by a voice that didn't work."""
    from kokoro import engine as eng

    b, did = _cpu_first(monkeypatch, onnx_ready=True)
    now, load_onnx = [1000.0], eng._load_onnx
    monkeypatch.setattr(eng, "time", types.SimpleNamespace(monotonic=lambda: now[0]))

    def no_memory(*args, **kwargs):
        raise MemoryError("bad allocation")

    def words_fail(self, *args, **kwargs):
        now[0] += took[0]
        raise RuntimeError("HIP out of memory")

    took = [0.0]
    monkeypatch.setattr(eng, "_load_onnx", no_memory)
    monkeypatch.setattr(eng.Backend, "synth", words_fail)
    c, load = _server(monkeypatch, b)
    health = load()
    assert (health["status"], health["cpu_first"], health["device"]) == ("idle", False, "cuda")
    for took[0] in (0.0, eng.CPU_RETRY_S / 2):
        did.clear()
        health = load()
        assert did.count("model") == 1, "the api made room on the card, so not the CPU"
        assert (health["status"], health["loaded"], health["error"]) == ("error", False, "HIP out of memory")
        assert not b._loaded()
        assert (health["cpu_first"], health["device"]) == (False, "cuda"), "a damaged file would fail again and again"
    now[0] += eng.CPU_RETRY_S / 2
    health = c.get("/health").json()
    assert (health["cpu_first"], health["device"]) == (True, "cpu")

    # Also when the first words end after that minute.
    load()
    took[0] = 2 * eng.CPU_RETRY_S
    health = load()
    assert (health["status"], health["cpu_first"]) == ("error", True)

    monkeypatch.setattr(eng, "_load_onnx", load_onnx)
    monkeypatch.setattr(eng.Backend, "synth", lambda self, *args, **kwargs: None)
    health = load()
    assert (health["status"], health["cpu_first"], health["device"]) == ("ready", True, "cpu")


def test_the_cpu_model_fetched_while_the_first_words_fail_on_the_card_is_used(monkeypatch):
    from kokoro import engine as eng

    b, _ = _cpu_first(monkeypatch, onnx_ready=False)
    fetched = []
    monkeypatch.setattr(eng, "_fetch_onnx_in_background", lambda env, done: fetched.append(done))

    def words_fail(self, *args, **kwargs):
        monkeypatch.setattr(eng, "_onnx_model_ready", lambda env: True)
        fetched[0]()
        raise RuntimeError("HIP out of memory")

    monkeypatch.setattr(eng.Backend, "synth", words_fail)
    health = _server(monkeypatch, b)[1]()
    assert (health["status"], health["cpu_first"], health["device"]) == ("error", True, "cpu")


def test_once_the_cpu_model_is_fetched_it_starts_there(monkeypatch):
    """Also when nothing loads or unloads it in between: a failed load."""
    from kokoro import engine as eng

    b, _ = _cpu_first(monkeypatch, onnx_ready=False)
    fetched = []
    monkeypatch.setattr(eng, "_fetch_onnx_in_background", lambda env, done: fetched.append(done))
    load_model = eng._load_model

    def broken(device, progress_cb):
        raise RuntimeError("HIP out of memory")

    monkeypatch.setattr(eng, "_load_model", broken)
    with pytest.raises(RuntimeError):
        b.load(lambda *a: None)
    assert not b.cpu_first()
    monkeypatch.setattr(eng, "_onnx_model_ready", lambda env: True)
    assert not b.cpu_start_failed(), "that was on the graphics card, whatever is there by now"
    fetched[0]()
    assert (b.device, b.cpu_first()) == ("cpu", True)

    # On the graphics card it says so, and after a failed start on the CPU too.
    monkeypatch.setattr(eng, "_onnx_model_ready", lambda env: False)
    monkeypatch.setattr(eng, "_load_model", load_model)
    b.load(lambda *a: None)
    monkeypatch.setattr(eng, "_onnx_model_ready", lambda env: True)
    fetched[1]()
    assert (b.device, b.cpu_first()) == ("cuda", False)
    b.unload()
    b.load(lambda *a: None)
    assert b.device == "cpu" and b.cpu_start_failed()
    fetched[1]()
    assert (b.device, b.cpu_first()) == ("cuda", False)
    b.load(lambda *a: None)
    assert len(fetched) == 2, "nothing to fetch when it is there"


def test_a_download_that_ends_during_a_load_waits_for_it(monkeypatch):
    """Or the engine says that it is on the CPU while it is on the card."""
    from kokoro import engine as eng

    b, _ = _cpu_first(monkeypatch, onnx_ready=False)
    load_model, threads = eng._load_model, []

    def fetch(env, done):
        threads.append(threading.Thread(target=done))

    def meanwhile(device, progress_cb):
        monkeypatch.setattr(eng, "_onnx_model_ready", lambda env: True)
        threads[0].start()
        threads[0].join(0.1)
        assert not b.cpu_first()
        return load_model(device, progress_cb)

    monkeypatch.setattr(eng, "_fetch_onnx_in_background", fetch)
    monkeypatch.setattr(eng, "_load_model", meanwhile)
    b.load(lambda *a: None)
    threads[0].join(10)
    assert (b.device, b.cpu_first()) == ("cuda", False)


def test_it_says_whether_loading_needs_a_download(monkeypatch):
    from kokoro import engine as eng

    monkeypatch.delenv("KOKORO_RUNTIME", raising=False)
    monkeypatch.setenv("ENGINE_DEVICE", "cpu")
    here = {"model": False, "pack": True}
    monkeypatch.setattr(eng, "_onnx_model_ready", lambda env: here["model"])
    store = type("Store", (), {"default_voice": "af_heart", "has_pack": lambda self, voice_id: here["pack"]})()
    monkeypatch.setattr(eng.Backend, "_voice_store", lambda self: store)
    b = eng.Backend()
    assert b.downloaded() is False
    here["model"] = True
    assert b.downloaded() is True
    here["pack"] = False
    assert b.downloaded() is False


def test_a_failed_move_is_tried_again_unless_that_cannot_help(monkeypatch):
    from kokoro import engine as eng

    b, did = _cpu_first(monkeypatch, onnx_ready=True)
    error = ["HIP out of memory. Tried to allocate 20 MiB"]

    def fails(device, progress_cb):
        did.append("try")
        raise RuntimeError(error[0])

    monkeypatch.setattr(eng, "_load_model", fails)

    def try_it() -> bool:
        with contextlib.suppress(RuntimeError):
            b.load_gpu()
        return b.cpu_first()

    b.load(lambda *a: None)
    assert [try_it() for _ in range(5)] == [True] * 5, "a full card passes"
    error[0] = "HIP error: invalid device function"
    assert [try_it() for _ in range(eng.GPU_TRIES)] == [True, True, False]
    b.load(lambda *a: None)
    assert b.cpu_first(), "a new load starts again"

    monkeypatch.setattr(sys.modules["torch"].cuda, "is_available", staticmethod(lambda: False))
    did.clear()
    assert not try_it() and did == [], "no card at all: at once, without loading anything"
