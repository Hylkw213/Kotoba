"""Every voice at about the same volume (#161).

Within one voice the parts of a book differ little in loudness (about half a
dB); two voices of the same engine differ by up to 10 dB. So each voice gets
one gain, from the loudness of a few of its parts, and keeps it: a heading
that is spoken louder stays louder. The stored audio is never changed: the
gain is applied when a part is served (`ogg_opus.with_gain`) or exported.

The measured levels are in `<data>/voice-levels.json`. Blocking (runs
ffmpeg the first time a voice is heard): call off the event loop.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import uuid
from collections.abc import Sequence
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

from app.config import get_data_dir
from app.services import audio_store, ogg_opus

if TYPE_CHECKING:
    from app.services.audio_store import Part

_log = logging.getLogger(__name__)

TARGET_LUFS = -24.0  # about where most voices are already
PEAK_DB = -1.0  # never louder than this
MAX_BOOST_DB = 10.0
STEP_DB = 0.5
# A level is kept once it is from this much speech; until then it is measured
# again, from more parts, each time.
ENOUGH_S = 8.0
MIN_PART_S = 2.0  # shorter ones are headings, spoken louder
MAX_PARTS = 6

_lock = threading.Lock()
_levels: dict[str, dict[str, list[float]]] = {}  # file -> voice -> [LUFS, peak dB]
_unmeasurable: set[tuple[str, int]] = set()  # files ffmpeg can't read (path, mtime)


def _path() -> Path:
    return get_data_dir() / "voice-levels.json"


def _load(path: Path) -> dict[str, list[float]]:
    if str(path) not in _levels:
        try:
            _levels[str(path)] = {k: [float(v[0]), float(v[1])] for k, v in json.loads(path.read_text()).items()}
        except (OSError, ValueError, TypeError, AttributeError, IndexError):
            _levels[str(path)] = {}
    return _levels[str(path)]


def _save(path: Path, levels: dict[str, list[float]]) -> None:
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(levels))
        tmp.replace(path)
    except OSError:
        _log.warning("couldn't save the voices' levels", exc_info=True)
    finally:
        tmp.unlink(missing_ok=True)


def measure(audio: Path | bytes) -> tuple[float, float] | None:
    """Loudness (LUFS) and peak (dB) of a file or its content; None for
    silence or what can't be read."""
    in_memory = isinstance(audio, bytes)
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", "pipe:0" if in_memory else str(audio), "-af", "ebur128=peak=true", "-f", "null", "-"],
            input=audio if isinstance(audio, bytes) else b"", capture_output=True, timeout=20, start_new_session=True,
        ).stderr.decode(errors="replace").rpartition("Summary:")[2]
    except (OSError, subprocess.SubprocessError):
        return None
    loudness, peak = re.search(r"I:\s+(-?[\d.]+) LUFS", out), re.search(r"Peak:\s+(-?[\d.]+) dBFS", out)
    if loudness is None or peak is None or float(loudness[1]) <= -69:
        return None
    return float(loudness[1]), float(peak[1])


def _read(opus: Path) -> Part | None:
    try:
        return audio_store.read_part(opus)
    except OSError:
        return None


def _measure_voice(opus: Path, first: Part, voice: tuple[str, str]) -> tuple[list[float] | None, bool]:
    """The voice's level from `first` (what `opus` was) and parts next to it, and whether that
    was enough speech to keep it."""
    found: list[tuple[float, tuple[float, float]]] = []
    tried = 0
    try:
        names = sorted(e.name for e in os.scandir(opus.parent) if e.name.endswith(".opus") and ".pad" not in e.name)
    except OSError:
        names = []
    for path in [opus, *(opus.parent / n for n in names if n != opus.name)]:
        if tried >= MAX_PARTS:
            break
        # What is measured is what was read with its sidecar: the file itself
        # can be another voice's by the time ffmpeg opens it.
        part = first if path == opus else _read(path)
        if part is None:
            continue
        side = part.sidecar
        seconds = float(side.get("duration_s") or 0.0)
        if (side.get("engine_id"), side.get("voice_id")) != voice or (path != opus and seconds < MIN_PART_S):
            continue
        key = (str(path), part.stat.st_mtime_ns)
        if key in _unmeasurable:
            continue
        tried += 1
        level = measure(part.opus)
        if level is None:
            _unmeasurable.add(key)
        else:
            found.append((seconds, level))
    speech = [x for x in found if x[0] >= MIN_PART_S]
    use = speech or found
    if not use:
        return None, False
    level = [median(x[1][0] for x in use), max(x[1][1] for x in use)]
    return level, sum(x[0] for x in speech) >= ENOUGH_S


def forget(engine_id: str, voice_id: str) -> None:
    """The voice is deleted: another one can get its id."""
    with _lock:
        path = _path()
        if _load(path).pop(f"{engine_id}|{voice_id}", None) is not None:
            _save(path, _load(path))


def level_clip(opus: bytes, engine_id: str, voice_id: str) -> bytes:
    """A sample of the voice at the voice's level: as it sounds in a book, or
    by its own loudness when no book was read in it yet. Blocking."""
    with _lock:
        level = _load(_path()).get(f"{engine_id}|{voice_id}")
    level = level or measure(opus)
    try:
        return ogg_opus.with_gain(opus, _gain(level)) if level else opus
    except ValueError:
        return opus


def _gain(level: Sequence[float]) -> float:
    loudness, peak = level
    gain = TARGET_LUFS - loudness
    if gain > 0:
        gain = min(gain, PEAK_DB - peak, MAX_BOOST_DB)
    return round(gain / STEP_DB) * STEP_DB


def gain_db(opus: Path, part: Part | None = None) -> float:
    """What to add to this part's audio, whoever's folder it is in: its
    sidecar says which voice it is. 0 when that can't be told. `part`: what
    `opus` was when the caller read it."""
    part = part or _read(opus)
    if part is None:
        return 0.0
    engine_id, voice_id = part.sidecar.get("engine_id"), part.sidecar.get("voice_id")
    if not engine_id or not voice_id:
        return 0.0
    voice: tuple[str, str] = (engine_id, voice_id)
    with _lock:
        path = _path()
        levels = _load(path)
        level = levels.get("|".join(voice))
        if level is None:
            level, enough = _measure_voice(opus, part, voice)
            if level is None:
                return 0.0
            if enough:
                levels["|".join(voice)] = level
                _save(path, levels)
    return _gain(level)
