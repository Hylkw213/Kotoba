"""Kokoro on ONNX Runtime instead of PyTorch: the default on a CPU
(`ENGINE_DEVICE=cpu`), see ADR 41. GPUs use PyTorch.

The same Kokoro-82M v1.0 weights, exported to ONNX by onnx-community with a
second output, `durations` (per-phoneme frame counts, before rounding), so
word timings stay native: `KModel` rounds them the same way
(`round(duration).clamp(min=1)`, kokoro/model.py) and `frontend.join_timestamps`
walks the result exactly as it walks the torch model's `pred_dur`. Compared
against the torch model on CPU (2026-12-06, an English paragraph, voice
af_heart): identical rounded durations, log-spectrogram correlation 0.993
(the generator injects random noise, so 1.0 isn't expected), same speed.

Why: the same speech without PyTorch, which is most of the CPU install and
of the engine's memory. It is also the way onto accelerators torch doesn't
drive -- NPUs
(AMD Ryzen AI via the VitisAI execution provider, Intel Core Ultra via
OpenVINO), DirectML on Windows -- chosen with `KOKORO_ONNX_PROVIDERS`. None
of those is tested yet (no such hardware here); the CPU provider is.

    KOKORO_RUNTIME=onnx|torch           use this, or torch, whatever the device
    KOKORO_ONNX_MODEL=fp32              which export: fp32 | fp16 | quantized | uint8
    KOKORO_ONNX_PROVIDERS=A,B           execution providers to try, in order;
                                        CPUExecutionProvider is always last
    KOKORO_ONNX_THREADS=N               CPU threads (default: physical cores;
                                        ORT's own default, every hardware
                                        thread, was ~30% slower on an 8-core
                                        Ryzen 7 7700 with SMT)

Everything here but `OnnxKokoro.__init__`/`run` is pure (no onnxruntime
import), so it's unit-tested without the model.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

logger = logging.getLogger("engine.kokoro.onnx")

ONNX_REPO_ID = "onnx-community/Kokoro-82M-v1.0-ONNX-timestamped"
# Pinned like the torch model's REVISION (looked up 2026-12-06).
ONNX_REVISION = "dd4401a9add81ac692d20e240d22ec9dda82cc29"
# fp32 is the default: the 8-bit exports differ audibly more from the torch
# model (log-spectrogram correlation 0.78 for `quantized`) and weren't faster
# on CPU. They're here for accelerators that want 8-bit/16-bit weights.
ONNX_VARIANTS = {
    "fp32": "onnx/model.onnx",
    "fp16": "onnx/model_fp16.onnx",
    "quantized": "onnx/model_quantized.onnx",
    "uint8": "onnx/model_uint8.onnx",
}
# The export speaks 1.44 times (3.2 dB) louder than the torch model: the same
# in every voice, and within 0.1 dB over a whole chapter (2026-12-19). Loud
# enough to clip, and to hear the change in a book that has audio from both.
OUTPUT_GAIN = 1 / 1.44
CPU_PROVIDER = "CPUExecutionProvider"
# Short names for the device string /health reports.
_PROVIDER_LABELS = {
    "CPUExecutionProvider": "cpu",
    "VitisAIExecutionProvider": "npu-amd",
    "OpenVINOExecutionProvider": "openvino",
    "QNNExecutionProvider": "npu-qualcomm",
    "DmlExecutionProvider": "directml",
    "CUDAExecutionProvider": "cuda",
    "ROCMExecutionProvider": "rocm",
    "MIGraphXExecutionProvider": "migraphx",
}


def runtime_from_env(env) -> tuple[str, bool]:
    """('onnx' or 'torch', was it asked for?). Not asked for, or not
    recognized: ONNX on a CPU, PyTorch on a GPU."""
    default = "onnx" if (env.get("ENGINE_DEVICE") or "cuda").strip().lower() == "cpu" else "torch"
    value = (env.get("KOKORO_RUNTIME") or "").strip().lower()
    if value in ("torch", "onnx"):
        return value, True
    if value:
        logger.warning("KOKORO_RUNTIME=%r isn't torch or onnx; using %s", value, default)
    return default, False


def variant_file(env) -> str:
    name = (env.get("KOKORO_ONNX_MODEL") or "fp32").strip().lower()
    if name not in ONNX_VARIANTS:
        logger.warning("KOKORO_ONNX_MODEL=%r isn't one of %s; using fp32", name, ", ".join(ONNX_VARIANTS))
        name = "fp32"
    return ONNX_VARIANTS[name]


def choose_providers(requested: str | None, available: list[str]) -> list[str]:
    """The providers to open the session with: the requested ones this
    onnxruntime build has, in the order given, then the CPU as fallback
    (ONNX Runtime runs whatever an accelerator can't take on the CPU)."""
    out: list[str] = []
    for name in (requested or "").split(","):
        name = name.strip()
        if not name or name in out or name == CPU_PROVIDER:
            continue
        if name in available:
            out.append(name)
        else:
            logger.warning("ONNX execution provider %s isn't available (have: %s); skipping", name, ", ".join(available))
    out.append(CPU_PROVIDER)
    return out


def device_label(providers_in_use: list[str]) -> str:
    """What /health says the engine runs on: the first (preferred) provider.
    The CPU is plain "cpu", as with torch: the api goes by that name to keep
    such an engine out of the video memory budget."""
    first = providers_in_use[0] if providers_in_use else CPU_PROVIDER
    if first == CPU_PROVIDER:
        return "cpu"
    return f"onnx:{_PROVIDER_LABELS.get(first, first)}"


def physical_cores(sys_cpu: Path = Path("/sys/devices/system/cpu"), cpu_count: int | None = None) -> int:
    """Physical cores (what torch uses too): distinct SMT sibling sets on
    Linux; elsewhere half the logical CPUs, assuming 2-way SMT."""
    try:
        siblings = {p.read_text().strip() for p in sys_cpu.glob("cpu[0-9]*/topology/thread_siblings_list")}
        if siblings:
            return len(siblings)
    except OSError:
        pass
    n = cpu_count if cpu_count is not None else (os.cpu_count() or 1)
    return max(1, n // 2) if n > 1 else 1


def thread_count(env) -> int:
    raw = (env.get("KOKORO_ONNX_THREADS") or "").strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return physical_cores()


def round_durations(durations: np.ndarray) -> np.ndarray:
    """The export's raw per-phoneme durations -> `pred_dur` as KModel makes
    it: rounded, at least one frame each, int64."""
    return np.maximum(np.rint(np.asarray(durations, dtype=np.float32).reshape(-1)), 1).astype(np.int64)


def phoneme_ids(phonemes: str, vocab: dict[str, int], context_length: int) -> np.ndarray:
    """`KModel.forward`'s input: known phonemes' ids between two 0 pads."""
    ids = [vocab[p] for p in phonemes if p in vocab]
    if len(ids) + 2 > context_length:
        raise ValueError(f"{len(ids) + 2} phoneme ids don't fit the model's context of {context_length}")
    return np.array([[0, *ids, 0]], dtype=np.int64)


@dataclass
class OnnxOutput:
    audio: np.ndarray  # float32, mono, 24 kHz
    pred_dur: np.ndarray  # int64, one per input id (pads included)


class OnnxKokoro:
    """One ONNX Runtime session over the exported model."""

    def __init__(self, model_path: str, vocab: dict[str, int], context_length: int, providers: str | None = None, threads: int | None = None):
        import onnxruntime as ort

        self.vocab = vocab
        self.context_length = context_length
        chosen = choose_providers(providers, ort.get_available_providers())
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if threads:
            opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(model_path, opts, providers=chosen)
        self.providers = self.session.get_providers()
        # ONNX Runtime keeps the memory of its biggest run so far, and every
        # chunk has another size: 1 GB and growing. Handing it back after each
        # run holds the engine at about 600 MB, at the same speed.
        self._run_options = ort.RunOptions()
        self._run_options.add_run_config_entry("memory.enable_memory_arena_shrinkage", "cpu:0")
        logger.info("Kokoro ONNX session on %s (%s)", ", ".join(self.providers), model_path)

    @property
    def device(self) -> str:
        return device_label(self.providers)

    def run(self, phonemes: str, ref_s: np.ndarray, speed: float) -> OnnxOutput:
        waveform, durations = self.session.run(
            None,
            {
                "input_ids": phoneme_ids(phonemes, self.vocab, self.context_length),
                "style": np.asarray(ref_s, dtype=np.float32).reshape(1, -1),
                "speed": np.array([speed], dtype=np.float32),
            },
            self._run_options,
        )
        return OnnxOutput(audio=np.asarray(waveform, dtype=np.float32).reshape(-1) * np.float32(OUTPUT_GAIN), pred_dur=round_durations(durations))
