"""Voices the user made that aren't blends (those are in `common/blends.py`):

- "design": made from a description (VoxCPM2). Describing a voice gives a
  different speaker on every take, so a book can't be read from the
  description itself. The user listens to a few takes and saves one: its
  audio becomes the reference clip every chunk is read with, and the voice
  stays the same through a whole book.
- "clone": a recording of somebody speaking, used as that clip (VoxCPM2, Zonos).
- "pace": another voice of the engine, read slower or faster (Zonos).

On disk, in `<models>/<engine>-voices` (next to the Hugging Face cache, so
"Remove download" leaves them alone):

    takes/<take id>.wav + .json     the last `MAX_TAKES` takes, not yet saved
    <kind>-<8 hex>.json [+ .wav]    a saved voice, its id without the language

Takes are files rather than memory so they survive an engine restart between
listening and saving. A voice's `.json` is written last and deleted first:
a voice is listed only while all its files are there.

The api's backup reads and writes the saved voices too: keep
apps/api/app/services/own_voices.py in step with these files.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from common.audio import pcm16_to_wav_bytes, trim_silence
from common.backend import VoiceManagementError
from common.languages import label
from common.schemas import Pace, Voice

logger = logging.getLogger("engine.own_voices")

MAX_TAKES = 12
MIN_CLIP_S = 3.0  # less speech than this is a poor example of a voice
CLIP_PEAK = 0.7  # a quiet recording would give a quiet voice
PACE_LABELS: dict[Pace, str] = {
    "very-slow": "very slow",
    "slow": "slow",
    "calm": "calm",
    "brisk": "brisk",
    "fast": "fast",
}
_TAKE_RE = re.compile(r"^[0-9a-f]{16}$")
MAX_TRIES = 4
_TRY_RE = re.compile(r"^try-([0-9a-f]{16})$")
_STEM_RE = re.compile(r"^(design|clone|pace)-[0-9a-f]{8}$")


def default_dir(engine_id: str) -> Path:
    hf_home = os.environ.get("HF_HOME")
    base = Path(hf_home).parent if hf_home else Path.home() / ".cache"
    return base / f"{engine_id}-voices"


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _check_name(name: str) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 60:
        raise VoiceManagementError(400, "the voice's name must be 1-60 characters")
    return name


@dataclass
class OwnVoice:
    kind: str
    language: str
    clip: Path | None  # design, clone
    base: str | None = None  # pace: the voice that is read slower or faster
    pace: Pace | None = None


class OwnVoiceStore:
    """Voice ids are `<language>_<kind>-<8 hex>`."""

    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self._lock = threading.RLock()
        self._tries: dict[str, OwnVoice] = {}  # paced voices only listened to

    # -- files ---------------------------------------------------------------

    @staticmethod
    def _read(path: Path) -> dict | None:
        """A take's or voice's details; None unless its files are fine."""
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(meta["description"], str) or not isinstance(meta["language"], str):
                raise ValueError("not a voice")
            if path.stem.startswith("pace-"):
                if meta["pace"] not in PACE_LABELS or not isinstance(meta["voice"], str):
                    raise ValueError("not a paced voice")
            elif not path.with_suffix(".wav").is_file():
                return None
            return meta
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("unreadable %s; ignoring it", path)
            return None

    def _save(self, kind: str, meta: dict, wav: bytes | None) -> Voice:
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            stem = f"{kind}-{secrets.token_hex(4)}"
            while (self.dir / f"{stem}.json").exists():
                stem = f"{kind}-{secrets.token_hex(4)}"
            if wav is not None:
                _write(self.dir / f"{stem}.wav", wav)
            _write(self.dir / f"{stem}.json", json.dumps(meta, ensure_ascii=False).encode())
            return self._voice(stem, meta)

    @staticmethod
    def _voice(stem: str, meta: dict) -> Voice:
        return Voice(
            id=f"{meta['language']}_{stem}",
            name=str(meta.get("name") or "My voice"),
            gender=meta.get("gender"),
            description=meta["description"],
            language=meta["language"],
            language_label=label(meta["language"]),
            removable=True,
            made=stem.partition("-")[0],  # pyright: ignore[reportArgumentType] -- the stem starts with one of these; pydantic checks it
        )

    # -- from a description --------------------------------------------------

    def keep_take(self, description: str, language: str, audio: np.ndarray, sample_rate: int) -> str:
        takes, take_id = self.dir / "takes", secrets.token_hex(8)
        with self._lock:
            takes.mkdir(parents=True, exist_ok=True)
            _write(takes / f"{take_id}.wav", pcm16_to_wav_bytes(audio, sample_rate))
            meta = {"description": description, "language": language}
            _write(takes / f"{take_id}.json", json.dumps(meta).encode())
            kept = sorted(takes.glob("*.json"), key=lambda p: p.stat().st_mtime_ns, reverse=True)
            for old in kept[MAX_TAKES:]:
                old.unlink(missing_ok=True)
                old.with_suffix(".wav").unlink(missing_ok=True)
        return take_id

    def save_take(self, take_id: str, name: str) -> Voice:
        name = _check_name(name)
        with self._lock:
            # The id becomes a file name: only ever one of ours.
            path = self.dir / "takes" / f"{take_id}.json"
            meta = self._read(path) if _TAKE_RE.match(take_id) else None
            if meta is None:
                raise VoiceManagementError(404, "That try is no longer there. Make a new one.")
            return self._save("design", {**meta, "name": name}, path.with_suffix(".wav").read_bytes())

    # -- from a recording ------------------------------------------------------

    def clone(
        self, name: str, language: str, audio: np.ndarray, sample_rate: int, try_out: bool = False
    ) -> Voice:
        name = "Try" if try_out else _check_name(name)
        audio, _ = trim_silence(audio, sample_rate)
        if len(audio) < MIN_CLIP_S * sample_rate:
            raise VoiceManagementError(400, "That recording is too short. Choose one with at least 3 seconds of speech.")
        a = audio.astype(np.float32)
        a *= CLIP_PEAK * 32767 / np.abs(a).max()
        meta = {"name": name, "language": language, "description": "Cloned from a recording"}
        if try_out:
            # A take like any other, which goes by itself after a few more.
            take = self.keep_take(meta["description"], language, a.astype(np.int16), sample_rate)
            return Voice(id=f"{language}_try-{take}", name=name, language=language, language_label=label(language))
        return self._save("clone", meta, pcm16_to_wav_bytes(a.astype(np.int16), sample_rate))

    # -- at another pace -------------------------------------------------------

    def at_pace(self, name: str, base: Voice, pace: Pace, try_out: bool = False) -> Voice:
        name = "Try" if try_out else _check_name(name)
        if base.made == "pace":
            raise VoiceManagementError(400, "choose the voice this one was made from")
        if try_out:
            voice_id = f"{base.language}_try-{secrets.token_hex(8)}"
            with self._lock:
                self._tries[voice_id] = OwnVoice("pace", base.language, None, base.id, pace)
                for old in list(self._tries)[:-MAX_TRIES]:
                    del self._tries[old]
            return Voice(id=voice_id, name=name, language=base.language, language_label=base.language_label)
        meta = {
            "name": name,
            "language": base.language,
            "gender": base.gender,
            "description": f"{base.name}, {PACE_LABELS[pace]}",
            "voice": base.id,
            "pace": pace,
        }
        return self._save("pace", meta, None)

    # -- saved voices ------------------------------------------------------------

    def _saved(self) -> list[tuple[str, dict]]:
        found = [(p.stem, self._read(p)) for p in self.dir.glob("*-*.json") if _STEM_RE.match(p.stem)]
        return [(stem, meta) for stem, meta in found if meta is not None]

    def list_voices(self) -> list[Voice]:
        return sorted((self._voice(s, m) for s, m in self._saved()), key=lambda v: (v.name.casefold(), v.id))

    def get(self, voice_id: str) -> OwnVoice | None:
        if voice_id in self._tries:
            return self._tries[voice_id]
        language, _, stem = voice_id.partition("_")
        if take := _TRY_RE.match(stem):
            path = self.dir / "takes" / f"{take[1]}.json"
            meta = self._read(path)
            if meta is None or meta["language"] != language:
                return None
            return OwnVoice("clone", language, path.with_suffix(".wav"))
        meta = self._read(self.dir / f"{stem}.json") if _STEM_RE.match(stem) else None
        if meta is None or meta["language"] != language:
            return None
        kind = stem.partition("-")[0]
        if kind == "pace":
            return OwnVoice(kind, language, None, meta["voice"], meta["pace"])
        return OwnVoice(kind, language, self.dir / f"{stem}.wav")

    def delete(self, voice_id: str) -> bool:
        with self._lock:
            if not _STEM_RE.match(voice_id.partition("_")[2]) or self.get(voice_id) is None:
                return False
            user = next((m for _, m in self._saved() if m.get("voice") == voice_id), None)
            if user is not None:
                raise VoiceManagementError(409, f"{user.get('name')} is made from this voice. Delete that one first.")
            path = self.dir / f"{voice_id.partition('_')[2]}.json"
            path.unlink(missing_ok=True)
            path.with_suffix(".wav").unlink(missing_ok=True)
            return True
