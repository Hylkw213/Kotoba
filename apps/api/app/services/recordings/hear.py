"""Writes down what is said in a recording, with the time of every word.

faster-whisper, as in `engines/common/align.py` (see there why not a CTC
aligner), but for hours at a time: the audio goes through in stretches of some
minutes, cut where it is quiet, and every stretch is saved as soon as it is
done. So a stop loses a few minutes of work at most, and the first parts of a
book can be played while the rest is still being listened to.

Blocking; runs in a worker process (`services/learning/worker.py`).

`heard.jsonl`, one line per stretch:
`{"from": s, "to": s, "language": "en", "words": [[word, start_ms, end_ms], ...]}`.
A word keeps its punctuation, and a leading space when one was heard before it.
`levels.bin`: how loud every 20 ms is, one byte each (0: silence, 255: full scale).
`starts.json`: the frame each file begins at, and the one the last ends at.
All three have `.tmp` behind their name until the whole recording was heard.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np

from app.atomic_write import write_atomic

RATE = 16000
FRAME = 320  # 20 ms, one Opus packet of `track`
FRAMES_PER_S = RATE // FRAME
# The first stretches are short: the sooner the book can be played.
STRETCHES_S = (60, 120, 240)
STRETCH_S = 600
QUIET_SEARCH_S = 20  # a stretch ends at the quietest place in its last so many seconds
# Whisper puts a word's start this much too early (`LATE_S` in engines/common/align.py).
LATE_MS = 53
DB_RANGE = 80.0
# Without a word for this long, while somebody speaks for at least so much of it.
HOLE_MS = 4000
HOLE_SPEECH_MS = 2000
NAMES = ("heard.jsonl", "levels.bin", "starts.json")
UNFINISHED = ".tmp"  # a backup leaves those out


class CantRead(RuntimeError):
    """The message is for the user."""


def decode(path: Path, skip_s: float = 0.0) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
            "-i", str(path), "-map", "0:a:0",
            *(["-ss", f"{skip_s:.3f}"] if skip_s else []),  # after -i: exact, also in an MP3 without an index
            "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1",
        ],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
    )


def levels_of(audio: np.ndarray) -> bytes:
    """One byte per 20 ms frame; `audio` is a whole number of frames."""
    frames = audio.reshape(-1, FRAME).astype(np.float32) / 32768.0
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    db = 20 * np.log10(np.maximum(rms, 1e-7))
    return np.clip((db + DB_RANGE) / DB_RANGE * 255, 0, 255).astype(np.uint8).tobytes()


def quiet_cut(levels: bytes, search: int) -> int:
    """The frame in the middle of the quietest third of a second within the last `search` frames."""
    a = np.frombuffer(levels, np.uint8).astype(np.float32)
    lo = max(0, len(a) - search)
    width = 17
    if len(a) - lo <= width:
        return len(a)
    mean = np.convolve(a[lo:], np.ones(width) / width, "valid")
    return lo + int(np.argmin(mean)) + width // 2


def stretches(path: Path, skip_frames: int, size_s: Callable[[], int]) -> Iterator[np.ndarray]:
    """The file from `skip_frames` on, in pieces of whole frames that end where it is quiet."""
    proc = decode(path, skip_frames / FRAMES_PER_S)
    assert proc.stdout is not None
    kept = np.zeros(0, np.int16)
    try:
        while True:
            want = size_s() * RATE - len(kept)
            raw = proc.stdout.read(max(0, want) * 2)
            audio = np.concatenate([kept, np.frombuffer(raw[: len(raw) // 2 * 2], np.int16)])
            if len(raw) < want * 2:  # the end
                if len(audio):
                    yield np.pad(audio, (0, -len(audio) % FRAME))
                break
            cut = quiet_cut(levels_of(audio), QUIET_SEARCH_S * FRAMES_PER_S) * FRAME
            yield audio[:cut]
            kept = audio[cut:]
        if proc.wait() != 0:
            raise CantRead(f"{path.name} can't be read: it is damaged, or not an audio file")
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.wait()


def _read(folder: Path, name: str) -> bytes:
    # Once more the first: it can get its final name right in between.
    for path in (folder / name, folder / f"{name}{UNFINISHED}", folder / name):
        try:
            return path.read_bytes()
        except FileNotFoundError:
            continue
    return b""


def load_starts(folder: Path) -> list[int]:
    """Where the files begin, as far as they were heard."""
    try:
        return [int(x) for x in json.loads(_read(folder, "starts.json"))]
    except (ValueError, TypeError):
        return [0]


def load_heard(folder: Path) -> list[dict[str, Any]]:
    """The stretches done so far. A last line that was cut off is left out."""
    out: list[dict[str, Any]] = []
    lines = _read(folder, "heard.jsonl").decode("utf-8", "replace").splitlines()
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            break
    return out


def load_levels(folder: Path) -> bytes:
    return _read(folder, "levels.bin")


def _recognizer(model_dir: str):
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    threads = int(os.environ.get("RECORDING_THREADS", "0")) or max(2, min(8, (os.cpu_count() or 4) // 2))
    return BatchedInferencePipeline(WhisperModel(model_dir, device="cpu", compute_type="int8", cpu_threads=threads))


def _holes(words: list[list[Any]], levels: bytes) -> list[tuple[int, int]]:
    """Where somebody speaks but no words were written down, in ms: now and
    then the recognizer gives up on most of a 30-second window."""
    a = np.frombuffer(levels, np.uint8).astype(np.float32)
    if not len(a):
        return []
    speech = np.percentile(a, 90) - 25 / DB_RANGE * 255  # 25 dB under the loud parts
    out = []
    ends = [0, *(e for _, _, e in words)]
    starts = [*(s for _, s, _ in words), len(a) * 20]
    for lo, hi in zip(ends, starts, strict=True):
        if hi - lo >= HOLE_MS and np.sum(a[lo // 20 : hi // 20] > speech) * 20 >= HOLE_SPEECH_MS:
            out.append((lo, hi))
    return out


def _words(pipeline: Any, audio: np.ndarray, language: str | None) -> tuple[str, list[list[Any]]]:
    samples = audio.astype(np.float32) / 32768.0
    segments, info = pipeline.transcribe(
        samples, language=language, beam_size=1, word_timestamps=True, batch_size=8,
        # Silero's own default drops quiet readers' sentence ends.
        vad_parameters={"min_silence_duration_ms": 500, "speech_pad_ms": 300},
    )
    words: list[list[Any]] = []
    for segment in segments:
        for w in segment.words or ():
            if w.word.strip():
                words.append([w.word, round(w.start * 1000) + LATE_MS, round(w.end * 1000) + LATE_MS])
    for lo, hi in _holes(words, levels_of(audio)):
        # Once more, that bit alone.
        begin = max(0, lo - 200)
        again, _ = pipeline.model.transcribe(
            samples[begin * RATE // 1000 : (hi + 200) * RATE // 1000], language=info.language, beam_size=5,
            word_timestamps=True, condition_on_previous_text=False, vad_filter=True,
        )
        more = [
            [w.word, round(w.start * 1000) + LATE_MS + begin, round(w.end * 1000) + LATE_MS + begin]
            for segment in again for w in segment.words or () if w.word.strip()
        ]
        # Not the edges of the words on either side.
        words += [w for w in more if lo - 50 <= (w[1] + w[2]) / 2 <= hi + 50]
    words.sort(key=lambda w: w[1])
    return info.language, words


def hear(
    folder: str, files: list[str], model_dir: str, language: str | None, report: Callable[..., None]
) -> dict[str, Any]:
    """Listens to what wasn't heard yet. Reports `("heard", seconds so far)`
    after every stretch."""
    out = Path(folder)
    if (out / "heard.jsonl").exists():
        done = load_heard(out)
        return {"language": done[0]["language"] if done else None, "duration_s": load_starts(out)[-1] / FRAMES_PER_S}
    heard_file, levels_file, starts_file = (out / f"{n}{UNFINISHED}" for n in NAMES)
    done = load_heard(out)
    levels = load_levels(out)
    starts = load_starts(out)
    frames = round(done[-1]["to"] * FRAMES_PER_S) if done else 0
    if len(levels) < frames or starts[-1] > frames or len(starts) > len(files):  # shouldn't be
        done, frames, starts = [], 0, [0]
    # Written again without anything a stop left half done.
    levels_file.write_bytes(levels[:frames])
    with heard_file.open("w", encoding="utf-8") as f:
        f.writelines(json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n" for d in done)
    language = language or (done[0]["language"] if done else None)
    count = len(done)
    pipeline = None

    def size_s() -> int:
        return STRETCHES_S[count] if count < len(STRETCHES_S) else STRETCH_S

    for i in range(len(starts) - 1, len(files)):
        for audio in stretches(Path(files[i]), frames - starts[i], size_s):
            pipeline = pipeline or _recognizer(model_dir)
            found, words = _words(pipeline, audio, language)
            language = language or found
            n, at = len(audio) // FRAME, round(frames / FRAMES_PER_S * 1000)
            with levels_file.open("ab") as f:
                f.write(levels_of(audio))
            line = {
                "from": frames / FRAMES_PER_S, "to": (frames + n) / FRAMES_PER_S, "language": language,
                "words": [[w, s + at, e + at] for w, s, e in words],
            }
            with heard_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
            frames += n
            count += 1
            report("heard", frames / FRAMES_PER_S)
        starts.append(frames)
        write_atomic(starts_file, json.dumps(starts))
    for name in reversed(NAMES):  # `heard.jsonl` last: it says that the others are complete
        (out / f"{name}{UNFINISHED}").replace(out / name)
    return {"language": language, "duration_s": frames / FRAMES_PER_S}
