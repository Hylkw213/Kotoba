"""The ONNX runtime option (`KOKORO_RUNTIME=onnx`, onnx_model.py): provider
choice, durations, input ids, threads, and the engine's dispatch to it.
No onnxruntime or model needed; run like the other engine tests:

    uv run --python 3.12 --with pytest --with pydantic --with numpy \\
        --with fastapi pytest engines/kokoro/tests
"""

import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from kokoro import onnx_model as om


def test_runtime_from_env():
    assert om.runtime_from_env({}) == "torch"
    assert om.runtime_from_env({"KOKORO_RUNTIME": "ONNX "}) == "onnx"
    assert om.runtime_from_env({"KOKORO_RUNTIME": "tensorrt"}) == "torch"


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
    assert om.device_label(["CPUExecutionProvider"]) == "onnx:cpu"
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
