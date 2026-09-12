"""Audio helpers shared by every engine: PCM <-> WAV <-> base64, trimming."""

from __future__ import annotations

import base64
import io
import wave

import numpy as np


def trim_trailing_silence(
    audio: np.ndarray, sample_rate: int, threshold: int = 200, pad_ms: float = 60.0
) -> np.ndarray:
    """Trim trailing (and leading) near-silence from an int16 mono buffer.

    `threshold` is an absolute int16 sample-amplitude cutoff. `pad_ms` of
    silence is kept after the trim point so words aren't clipped.
    """
    if audio.size == 0:
        return audio
    pad = int(sample_rate * pad_ms / 1000)
    above = np.flatnonzero(np.abs(audio) > threshold)
    if above.size == 0:
        return audio[:0]
    start = max(0, above[0] - pad)
    end = min(audio.size, above[-1] + 1 + pad)
    return audio[start:end]


def pcm16_to_wav_bytes(audio: np.ndarray, sample_rate: int) -> bytes:
    """Encode an int16 mono numpy array as a WAV file (bytes)."""
    if audio.dtype != np.int16:
        raise ValueError(f"expected int16 audio, got {audio.dtype}")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)  # int16
        wf.setframerate(sample_rate)
        wf.writeframes(audio.tobytes())
    return buf.getvalue()


def wav_bytes_to_b64(wav_bytes: bytes) -> str:
    return base64.b64encode(wav_bytes).decode("ascii")


def pcm16_to_wav_b64(audio: np.ndarray, sample_rate: int) -> str:
    return wav_bytes_to_b64(pcm16_to_wav_bytes(audio, sample_rate))


def wav_b64_to_pcm16(wav_b64: str) -> tuple[np.ndarray, int]:
    """Decode a base64 WAV back into (int16 mono array, sample_rate). Used by tests."""
    wav_bytes = base64.b64decode(wav_b64)
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        sample_rate = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
        channels = wf.getnchannels()
    audio = np.frombuffer(raw, dtype=np.int16)
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1).astype(np.int16)
    return audio, sample_rate
