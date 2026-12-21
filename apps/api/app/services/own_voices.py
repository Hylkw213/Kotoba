"""The files of the voices the user made, for the backup (services/backup.py).

The engines keep them outside the data folder, next to the Hugging Face
cache, in `<engine>-voices/` (engines/common/blends.py, own_voices.py there,
engines/kokoro/voice_store.py; the api can't import those, so what it needs to
know is repeated here):

- Kokoro, Kitten: `blends.json`, a list of recipes. Kokoro's folder also holds
  downloaded packs, which are not the user's.
- VoxCPM2, Zonos: `<design|clone|pace>-<8 hex>.json`, and a `.wav` next to it
  except for a pace. `takes/` holds tries nobody saved.

The engines write whole files with a rename and read them on every request, so
no file is ever seen half written, and a voice put here shows up at once. Voice
ids are random and a saved voice never changes: the same id is the same voice.
"""

from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import secrets
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TypeGuard

_log = logging.getLogger(__name__)

BLEND_ENGINES = ("kokoro", "kitten")
CLIP_ENGINES = ("voxcpm", "zonos")
BLENDS = "blends.json"

MAX_VOICES = 1000  # per engine
MAX_JSON_BYTES = 1024 * 1024
MAX_WAV_BYTES = 32 * 1024 * 1024
MAX_CLIP_S = 120  # a recording is cut to 20 s, a take is about 10

_PACES = ("very-slow", "slow", "calm", "brisk", "fast")
_STEM = r"(?:design|clone|pace)-[0-9a-f]{8}"
_FILE_RE = re.compile(rf"{_STEM}\.json|(?:design|clone)-[0-9a-f]{{8}}\.wav")
_LANGUAGE_RE = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*")
_BLEND_ID_RE = re.compile(r"[A-Za-z0-9-]{2,20}_blend_[0-9a-f]{8}")
_VOICE_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
# What an engine's own voice is never called: one the user made, or tried.
_MADE_RE = re.compile(rf".*_(?:{_STEM}|(?:blend|try)[_-].*)")


def _base_dir() -> Path:
    home = os.environ.get("HF_HOME")
    return Path(home).parent if home else Path.home() / ".cache"


def folder(engine_id: str) -> Path:
    if engine_id == "kokoro" and os.environ.get("KOKORO_VOICES_DIR"):
        return Path(os.environ["KOKORO_VOICES_DIR"])
    return _base_dir() / f"{engine_id}-voices"


# -- checks ----------------------------------------------------------------


def size_limit(engine_id: str, name: str) -> int | None:
    """The largest size of a file a backup can hold; None: it can't hold it."""
    if engine_id in BLEND_ENGINES and name == BLENDS:
        return MAX_JSON_BYTES
    if engine_id in CLIP_ENGINES and _FILE_RE.fullmatch(name):
        return MAX_WAV_BYTES if name.endswith(".wav") else MAX_JSON_BYTES
    return None


def _read(path: Path, limit: int) -> bytes:
    with open(path, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{path.name} is too large")
    return data


def _json(data: bytes) -> Any:
    try:
        return json.loads(data)
    except RecursionError as exc:
        raise ValueError("nested too deep") from exc


def _text(value: Any, longest: int) -> TypeGuard[str]:
    return isinstance(value, str) and len(value) <= longest


def _is_blend(b: Any) -> bool:
    if not isinstance(b, dict) or not _text(b.get("id"), 128) or not _BLEND_ID_RE.fullmatch(b["id"]):
        return False
    parts = b.get("components")
    if not _text(b.get("name"), 60) or not b["name"].strip() or not isinstance(parts, list) or not 2 <= len(parts) <= 4:
        return False
    voices, total = set(), 0.0
    for c in parts:
        if not isinstance(c, dict) or not isinstance(c.get("voice"), str) or type(c.get("weight")) not in (int, float):
            return False
        # A blend of a blend could be made of itself.
        if not _VOICE_ID_RE.fullmatch(c["voice"]) or _MADE_RE.fullmatch(c["voice"]) or not 0 < c["weight"] <= 1:
            return False
        voices.add(c["voice"])
        total += c["weight"]
    return len(voices) == len(parts) and math.isclose(total, 1, abs_tol=0.01)


def _blends(data: bytes) -> list[Any]:
    found = _json(data)
    if not isinstance(found, list):
        raise ValueError("not a list of blends")
    return found


def _check_wav(data: bytes) -> None:
    try:
        with wave.open(io.BytesIO(data)) as w:
            rate, frames = w.getframerate(), w.getnframes()
            if (w.getnchannels(), w.getsampwidth()) != (1, 2) or not 8000 <= rate <= 192000:
                raise ValueError("not mono 16-bit audio")
            # The header may promise more than there is.
            if not rate / 2 <= frames <= rate * MAX_CLIP_S or len(w.readframes(frames)) != frames * 2:
                raise ValueError("too short, too long or cut off")
    except (wave.Error, EOFError, RuntimeError) as exc:
        raise ValueError("not a WAV file") from exc


def _voice(top: Path, stem: str, clips: set[str] | None = None) -> tuple[str, dict[str, bytes]]:
    """A saved voice's id and files (by name), checked. `clips` are the ids of
    the designed and cloned voices a pace can be made from (None: any)."""
    files = {f"{stem}.json": _read(top / f"{stem}.json", MAX_JSON_BYTES)}
    meta = _json(files[f"{stem}.json"])
    if (
        not isinstance(meta, dict)
        or not _text(meta.get("language"), 20)
        or not _LANGUAGE_RE.fullmatch(meta["language"])
        or not _text(meta.get("description"), 1000)
        or not _text(meta.get("name", ""), 60)
        or not (meta.get("gender") is None or _text(meta["gender"], 20))
    ):
        raise ValueError("not a voice")
    if stem.startswith("pace-"):
        base = meta.get("voice")
        if meta.get("pace") not in _PACES or not _text(base, 128) or not _VOICE_ID_RE.fullmatch(base):
            raise ValueError("not a paced voice")
        if not base.startswith(f"{meta['language']}_"):
            raise ValueError("made from a voice of another language")
        if _MADE_RE.fullmatch(base) and (
            not base.partition("_")[2].startswith(("design-", "clone-")) or (clips is not None and base not in clips)
        ):
            raise ValueError("the voice it is made from is missing")
    else:
        files[f"{stem}.wav"] = _read(top / f"{stem}.wav", MAX_WAV_BYTES)
        _check_wav(files[f"{stem}.wav"])
    return f"{meta['language']}_{stem}", files


def _stems(top: Path) -> list[str]:
    """Paces last: they can be made from one of the others."""
    try:
        names = os.listdir(top)
    except (FileNotFoundError, NotADirectoryError):
        return []
    stems = [n.removesuffix(".json") for n in names if n.endswith(".json") and _FILE_RE.fullmatch(n)]
    return sorted(stems, key=lambda s: (s.startswith("pace-"), s))


# -- backing up ------------------------------------------------------------


def collect() -> Iterator[tuple[dict[str, bytes], int]]:
    """Every voice the user made: files as `<engine>/<name>`, and how many
    voices they are. One that is damaged, or deleted meanwhile, is left out."""
    for engine_id in BLEND_ENGINES:
        path = folder(engine_id) / BLENDS
        try:
            found = {b["id"]: b for b in _blends(_read(path, MAX_JSON_BYTES)) if _is_blend(b)}
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            _log.warning("backup: skipping %s: %s", path, exc)
            continue
        blends = list(found.values())[:MAX_VOICES]
        if blends:
            yield {f"{engine_id}/{BLENDS}": json.dumps(blends, indent=2).encode()}, len(blends)
    for engine_id in CLIP_ENGINES:
        top, clips = folder(engine_id), set()
        for stem in _stems(top)[:MAX_VOICES]:
            try:
                voice_id, files = _voice(top, stem, clips)
            except (OSError, ValueError) as exc:
                _log.warning("backup: skipping voice %s of %s: %s", stem, engine_id, exc)
                continue
            clips.add(voice_id)
            yield {f"{engine_id}/{name}": data for name, data in files.items()}, 1


# -- restoring -------------------------------------------------------------


def check_unpacked(top: Path) -> None:
    """ValueError unless every file in `top/<engine>/` is part of a whole voice."""
    for engine_id in BLEND_ENGINES:
        path = top / engine_id / BLENDS
        if path.exists():
            blends = _blends(_read(path, MAX_JSON_BYTES))
            if len(blends) > MAX_VOICES or not all(map(_is_blend, blends)) or len({b["id"] for b in blends}) < len(blends):
                raise ValueError("not a list of blends")
    for engine_id in CLIP_ENGINES:
        if not (top / engine_id).is_dir():
            continue
        stems = _stems(top / engine_id)
        if len(stems) > MAX_VOICES:
            raise ValueError("too many voices")
        clips: set[str] = set()
        expected: set[str] = set()
        for stem in stems:
            voice_id, files = _voice(top / engine_id, stem, clips)
            clips.add(voice_id)
            expected.update(files)
        if set(os.listdir(top / engine_id)) != expected:
            raise ValueError("part of a voice is missing")


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())  # the unpacked copy is deleted after this
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def install(top: Path) -> None:
    """Adds the checked voices in `top/<engine>/` to the engines' folders. What
    is there already stays, also when it isn't in the backup. Can be repeated."""
    for engine_id in BLEND_ENGINES:
        if not (top / engine_id / BLENDS).exists():
            continue
        path = folder(engine_id) / BLENDS
        try:
            have = _blends(path.read_bytes())
        except (FileNotFoundError, ValueError):
            have = []  # as the engine sees it
        ids = {b.get("id") for b in have if isinstance(b, dict)}
        new = [b for b in _blends((top / engine_id / BLENDS).read_bytes()) if b["id"] not in ids]
        if new:
            path.parent.mkdir(parents=True, exist_ok=True)
            _write(path, json.dumps([*have, *new], indent=2).encode())
    for engine_id in CLIP_ENGINES:
        dest = folder(engine_id)
        for stem in _stems(top / engine_id):
            try:
                _voice(dest, stem)
                continue  # already here
            except (OSError, ValueError):
                pass
            dest.mkdir(parents=True, exist_ok=True)
            _, files = _voice(top / engine_id, stem)
            for name, data in reversed(files.items()):  # the .json last: it makes the voice show up
                _write(dest / name, data)
