"""One word or sentence said out loud, in the book's own voice when it has
one in the language. Kept in `<data>/learning/clips`, so hearing it again, or
exporting it, costs nothing. Old ones go once there are too many."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

from app.atomic_write import write_atomic
from app.config import get_data_dir
from app.db import Database
from app.services import audio_store, doc_language, voice_models

MAX_CLIPS = 3000


class NoVoice(Exception):
    """No voice here speaks the language."""


async def voice_for(db: Database, engines: Any, language: str, doc: Any = None) -> tuple[str, str]:
    """(engine, voice) for `language`: the book's, else the one preferred for
    the language, else the first that speaks it on a downloaded model."""
    row = await (await db.execute("SELECT default_engine_id, preferred_voices_json FROM settings WHERE id = 1")).one()
    preferred = json.loads(row["preferred_voices_json"] or "{}")
    order: list[tuple[str, str | None]] = []
    if doc is not None and doc["engine_id"]:
        order.append((doc["engine_id"], doc["voice_id"]))
    order += [(e, by.get(language)) for e, by in preferred.items() if by.get(language)]
    order += [(e, None) for e in sorted(engines.configs, key=lambda e: e != row["default_engine_id"])]
    for engine_id, wanted in order:
        cfg = engines.configs.get(engine_id)
        if cfg is None or not voice_models.is_available(cfg):
            continue
        voices = [v for v in await engines.voices(engine_id) if doc_language.same_language(v.get("language", "en-US"), language)]
        if wanted is not None:
            if any(v["id"] == wanted for v in voices):
                return engine_id, wanted
        elif (found := doc_language.pick_voice(voices, language, None)) is not None:
            return engine_id, found
    raise NoVoice(language)


def _path(engine_id: str, voice_id: str, text: str) -> Path:
    digest = hashlib.sha256("\0".join((engine_id, voice_id, text)).encode()).hexdigest()[:32]
    return get_data_dir() / "learning" / "clips" / f"{digest}.opus"


async def clip(engines: Any, engine_id: str, voice_id: str, text: str, language: str) -> bytes:
    """The text as Ogg/Opus."""
    from textpipe.normalize import normalize

    path = _path(engine_id, voice_id, text)
    if path.exists():
        path.touch()
        return path.read_bytes()
    await engines.acquire(engine_id)
    made = await engines.synthesize(engine_id, normalize(text, language).text, voice_id, 1.0)
    opus = await audio_store.encode_wav_to_opus(base64.b64decode(made.audio_wav_b64))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, opus)
    _prune(path.parent)
    return opus


def _prune(folder: Path) -> None:
    clips = list(folder.glob("*.opus"))
    if len(clips) > MAX_CLIPS:
        clips.sort(key=lambda p: p.stat().st_mtime)
        for p in clips[: len(clips) - MAX_CLIPS + 100]:
            p.unlink(missing_ok=True)


async def to_mp3(opus: bytes) -> bytes:
    """For Anki: its phone apps don't all play Opus."""
    return await audio_store._run_ffmpeg(["-i", "pipe:0", "-c:a", "libmp3lame", "-q:a", "5", "-f", "mp3", "pipe:1"], opus)
