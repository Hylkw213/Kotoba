"""Where a player can stop between two words without cutting a sound, for
listening word by word (#325).

A word's `s` and `e` say when it is spoken, for the highlight. In connected
speech that isn't always a good place to cut: "stop" is at the quietest spot
near the boundary, further from it only when it is clearly quieter there.

`with_stops` also brings the times of audio made before this up to date, the
first time they are needed: see `_renewed`. The audio itself isn't made again.
"""

from __future__ import annotations

import asyncio
import base64
import logging
from pathlib import Path
from typing import Any

import numpy as np

from app.atomic_write import write_atomic
from app.db import Database
from app.engine_schemas import AlignResponse
from app.services import audio_store, timings
from app.services.engines import EngineManager
from app.services.learning import tokens

logger = logging.getLogger(__name__)

RATE = 24000
STEP_S = 0.005
# Loudness is taken over this much sound: a period of a low voice is 12 ms.
WINDOW_S = 0.025
# How far from the boundary to look, by how the word was timed: the times of
# an aligner are off by more.
REACH_S = {"native": 0.045, "aligned": 0.08}
# At the edge of its reach a spot must be this much quieter (dB) than on the
# boundary itself. Less, and it falls for the silence inside a "t" or "k".
FAR_DB = {"native": 35.0, "aligned": 50.0}
# From here on it is a pause, and the stop goes inside it.
PAUSE_S = 0.08
QUIETEST_DB = -60.0
# This much below the loud parts of the voice nothing is heard any more.
SILENT_DB = 32.0

# Times from before `audio_store.TIMES_VERSION` 2: Kokoro's words then began
# and ended this much too early.
OLD_KOKORO_EARLY_S = 0.05
# Two takes of the same text by the same voice are as long, when the model
# decides the length up front.
SAME_LENGTH_S = 0.06


def loudness(sound: np.ndarray, rate: int = RATE) -> np.ndarray:
    """dB around every `STEP_S` of `sound` (float, -1..1)."""
    step, half = round(rate * STEP_S), round(rate * WINDOW_S) // 2
    padded = np.pad(np.asarray(sound, dtype=np.float64), half)
    power = np.concatenate(([0.0], np.cumsum(padded * padded)))
    at = np.arange(0, len(sound) + 1, step)
    return np.maximum(10 * np.log10((power[at + 2 * half] - power[at]) / (2 * half) + 1e-12), QUIETEST_DB)


def stop_times(words: list[dict[str, Any]], db: np.ndarray, duration_s: float, source: str) -> list[float]:
    """For each word, when to stop after it."""
    source = source if source in REACH_S else "aligned"
    reach, far_db = REACH_S[source], FAR_DB[source]
    out: list[float] = []
    before = 0.0
    for w, after in zip(words, [*words[1:], None]):
        end = min(w["e"], duration_s)
        start = max(end, after["s"]) if after else duration_s
        # Never past the middle of a word next to it: that is its loud part.
        low = max(before, (w["s"] + end) / 2, end - reach)
        high = min(duration_s, start + reach)
        if after:
            high = min(high, (start + max(start, after["e"])) / 2)
        first, last = round(low / STEP_S), min(round(high / STEP_S), len(db) - 1)
        if last <= first:
            out.append(round(max(before, min((end + start) / 2, duration_s)), 3))
        else:
            at = np.arange(first, last + 1) * STEP_S
            if start - end >= PAUSE_S:
                off = np.maximum(np.maximum(end - at, at - start), 0.0) / reach
                # Anywhere in the silence will do; rather the middle of it.
                off = off + 0.1 * np.abs(at - (end + start) / 2) / (start - end)
            else:
                off = np.abs(at - (end + start) / 2) / (reach + (start - end) / 2)
            out.append(round(float(at[np.argmin(db[first : last + 1] + far_db * off**2)]), 3))
        before = out[-1]
    return out


def silence_around(stops: list[float], db: np.ndarray) -> list[float]:
    """How long the voice itself is silent where each stop is, in seconds: a
    player that stops there adds only the rest of the pause it wants."""
    silent = db < np.percentile(db, 95) - SILENT_DB
    # For each step, the last one before it and the first after it with sound.
    at = np.arange(len(db))
    before = np.maximum.accumulate(np.where(silent, -1, at))
    after = np.minimum.accumulate(np.where(silent, len(db), at)[::-1])[::-1]
    steps = np.clip(np.round(np.asarray(stops) / STEP_S).astype(int), 0, len(db) - 1)
    return [round(float((after[i] - before[i] - 1) * STEP_S), 3) if silent[i] else 0.0 for i in steps]


def split_at(words: list[dict[str, Any]], ends: set[int]) -> list[dict[str, Any]]:
    """`words`, those with one of `ends` inside cut in two there. For Chinese
    and Japanese: the voice can take 一只 for a word where the reader has two.
    A character is about a syllable, so each gets its share of the time."""
    out: list[dict[str, Any]] = []
    for w in words:
        first, last = w["char_start"], w["char_end"]
        cuts = [first, *sorted(e for e in ends if first < e < last), last]
        each = (w["e"] - w["s"]) / max(1, last - first)
        for a, b in zip(cuts, cuts[1:]):
            out.append({
                "w": w["w"][a - first : b - first], "char_start": a, "char_end": b,
                "s": w["s"] + each * (a - first), "e": w["s"] + each * (b - first),
            })
    return out


async def with_stops(
    db: Database, engines: EngineManager, doc_id: str, chunk: dict[str, Any], engine_id: str, voice_id: str, speed: float
) -> dict[str, Any]:
    """The chunk's sidecar, with a `stop` for each word: seconds, never
    earlier than the one before; and `quiet`, how long the silence there is. No `stop` when nobody knows when the words
    are said. Chinese and Japanese words end wherever the reader's do.
    Raises FileNotFoundError when the audio is gone."""
    where = (doc_id, engine_id, voice_id, speed, chunk["id"])
    jpath = audio_store.json_path(*where)
    sidecar = await asyncio.to_thread(audio_store.load_sidecar, jpath)
    if not sidecar.get("words"):
        return sidecar
    opus = await asyncio.to_thread(audio_store.opus_path(*where).read_bytes)
    pcm = await audio_store.opus_to_pcm(opus, RATE)
    if (sidecar.get("times") or 1) < audio_store.TIMES_VERSION:
        async with _renewing:  # one at a time: the player asks for several parts at once
            sidecar = await asyncio.to_thread(audio_store.load_sidecar, jpath)
            if (sidecar.get("times") or 1) < audio_store.TIMES_VERSION:
                sidecar = await _renew(db, engines, where, chunk, sidecar, pcm)
    source = sidecar["timing_source"]
    if source in REACH_S:
        language = (chunk.get("language") or "").split("-")[0]
        if language in tokens.UNSPACED:
            found = await asyncio.to_thread(tokens.tokenize, chunk["text"], language)
            sidecar["words"] = split_at(sidecar["words"], {t.end for t in found})
        sound = np.frombuffer(pcm, dtype=np.int16) / 32768
        db_ = await asyncio.to_thread(loudness, sound)
        stops = stop_times(sidecar["words"], db_, float(sidecar["duration_s"]), source)
        for w, stop, quiet in zip(sidecar["words"], stops, silence_around(stops, db_)):
            w["stop"], w["quiet"] = stop, quiet
    return sidecar


_renewing = asyncio.Lock()


async def _renew(
    db: Database, engines: EngineManager, where: tuple[str, str, str, float, str], chunk: dict[str, Any],
    sidecar: dict[str, Any], pcm: bytes,
) -> dict[str, Any]:
    """The sidecar with better times for the audio there is, and those kept
    beside it. When it can't be done now, the sidecar as it is."""
    doc_id, engine_id, voice_id, speed, chunk_id = where
    duration = float(sidecar["duration_s"])
    if engine_id == "kokoro" and sidecar["timing_source"] == "native":
        for w in sidecar["words"]:
            w["s"], w["e"] = (min(t + OLD_KOKORO_EARLY_S, duration) for t in (w["s"], w["e"]))
    else:
        try:
            found = await _ask_engine(engines, where, chunk, duration, pcm)
        except Exception:  # noqa: BLE001 -- listening goes on with the times there are
            logger.warning("no better word times for %s/%s now", doc_id, chunk_id, exc_info=True)
            return sidecar
        if found is not None:
            sidecar["words"], sidecar["timing_source"] = found
    sidecar["times"] = audio_store.TIMES_VERSION
    if await asyncio.to_thread(_keep, where, sidecar):
        async with db.transaction() as tx:
            await tx.execute(
                "UPDATE chunk_audio SET timing_source=? WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? AND chunk_id=?",
                (sidecar["timing_source"], *where),
            )
    return sidecar


async def _ask_engine(
    engines: EngineManager, where: tuple[str, str, str, float, str], chunk: dict[str, Any], duration: float, pcm: bytes
) -> tuple[list[dict[str, Any]], str] | None:
    """The words' times and where they are from. An engine that predicts how
    long each sound lasts does so again, the same (the new audio is thrown
    away). Another one listens to the audio there is. None: neither works."""
    _, engine_id, voice_id, speed, _ = where
    text = chunk["normalized_text"]
    await engines.acquire(engine_id)
    status = await engines.get_status(engine_id)
    words: list[Any] | None = None
    source = "aligned"
    if status.get("timing_source") == "native":
        made = await engines.synthesize(engine_id, text, voice_id, speed)
        if abs(made.duration_s - duration) <= SAME_LENGTH_S:
            words, source = made.words, "native"
    if not words:
        body = {
            "text": text,
            "language": chunk.get("language"),
            "audio_wav_b64": base64.b64encode(audio_store.pcm_to_wav(pcm, RATE)).decode("ascii"),
        }
        r = await engines.manage_voices(engine_id, "POST", "/align", body)
        if r.status_code == 501:  # it has no recognizer
            return None
        r.raise_for_status()
        words = AlignResponse.model_validate(r.json()).words
    mapped, source_out = timings.compute_words(
        chunk_text=chunk["text"], chunk_normalized_text=text, engine_words=[w.model_dump() for w in words] if words else None,
        engine_timing_source=source, duration_s=duration, language=chunk.get("language"),
    )
    return mapped, source_out


def _keep(where: tuple[str, str, str, float, str], sidecar: dict[str, Any]) -> bool:
    """Writes the sidecar back, unless the audio was deleted or made again."""
    jpath: Path = audio_store.json_path(*where)
    with audio_store.AUDIO_DELETE_LOCK:
        try:
            now = audio_store.load_sidecar(jpath)
            if (now.get("text_hash"), now.get("duration_s")) != (sidecar.get("text_hash"), sidecar.get("duration_s")):
                return False
            write_atomic(jpath, audio_store.pack_sidecar(sidecar))
        except (OSError, ValueError):
            return False
    return True
