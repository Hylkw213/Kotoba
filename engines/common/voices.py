"""Reference-clip voice store for cloning engines (Chatterbox, TADA) — M5.

`POST /voices` (multipart WAV/MP3/etc + name) normalizes the clip to mono
24 kHz WAV via ffmpeg, validates its duration is 3-30s, and stores it under
`<models_root>/voices/<engine_id>/<voice_id>.wav` (`models_root` defaults to
`/models`, the bind mount every engine container shares — see
`docker-compose.yml`'s `x-rocm` anchor). `voice_id` is a slug of the
uploaded name, de-duplicated if it collides with an existing clip.

`list_stored_voices()` returns only the user-uploaded clips living in that
directory; a concrete engine's `voices()` (e.g. `engines/chatterbox/
engine.py`) merges this with its own shipped CC0 clips (which live inside
the image, not this bind mount) so `GET /voices` returns one combined list
with `user_uploaded` set accordingly. Preset-voice engines (Kokoro,
Qwen3-TTS) don't use this module at all — their `voices()` returns a static
list from `voices.json`/code.
"""

from __future__ import annotations

import asyncio
import re
import tempfile
import unicodedata
from pathlib import Path

from common.schemas import Voice

MIN_DURATION_S = 3.0
MAX_DURATION_S = 30.0
TARGET_SAMPLE_RATE = 24000


class VoiceValidationError(ValueError):
    """Raised for a malformed/out-of-range upload; server.py maps this to a 400."""


def voices_dir(engine_id: str, models_root: str | Path = "/models") -> Path:
    return Path(models_root) / "voices" / engine_id


def _slugify(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", normalized).strip("-").lower()
    return slug or "voice"


def _unique_id(engine_id: str, name: str, models_root: str | Path) -> str:
    base = _slugify(name)
    d = voices_dir(engine_id, models_root)
    candidate = base
    n = 2
    while (d / f"{candidate}.wav").exists():
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def _display_name(voice_id: str) -> str:
    return voice_id.replace("-", " ").replace("_", " ").title()


async def _run_ffmpeg(args: list[str], input_bytes: bytes) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(input=input_bytes)
    if proc.returncode != 0:
        raise VoiceValidationError(
            f"could not read/convert audio clip: {stderr.decode(errors='replace')[:300]}"
        )
    return stdout


async def _probe_duration_s(data: bytes) -> float:
    # ffprobe can't determine a plain WAV/PCM container's duration from a
    # non-seekable stream (`pipe:0`) — it needs the file size to divide by
    # bitrate, which requires seeking to EOF. Fed via a pipe it silently
    # reports `duration=N/A` (exit code 0, so this isn't caught by the
    # returncode/empty-stdout check below) instead of erroring; float("N/A")
    # then raises. Probing a real temp file instead of a pipe sidesteps
    # this entirely.
    with tempfile.NamedTemporaryFile(suffix=".upload") as tmp:
        tmp.write(data)
        tmp.flush()
        proc = await asyncio.create_subprocess_exec(
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            tmp.name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
    if proc.returncode != 0 or not stdout.strip():
        raise VoiceValidationError(
            f"could not read audio clip (not a valid audio file?): "
            f"{stderr.decode(errors='replace')[:300]}"
        )
    try:
        return float(stdout.decode().strip())
    except ValueError as exc:
        raise VoiceValidationError(
            f"could not determine clip duration (ffprobe returned {stdout.decode().strip()!r})"
        ) from exc


async def add_voice(
    engine_id: str, name: str, data: bytes, models_root: str | Path = "/models"
) -> Voice:
    """Validates and stores an uploaded reference clip; returns its `Voice`
    entry (`user_uploaded=True`). Raises `VoiceValidationError` (-> 400) on
    an empty/unreadable file, an empty name, or a duration outside
    [3, 30] seconds."""
    if not data:
        raise VoiceValidationError("uploaded file is empty")
    if not name or not name.strip():
        raise VoiceValidationError("name must not be empty")

    duration_s = await _probe_duration_s(data)
    if not (MIN_DURATION_S <= duration_s <= MAX_DURATION_S):
        raise VoiceValidationError(
            f"clip duration {duration_s:.1f}s outside allowed range "
            f"[{MIN_DURATION_S:.0f}, {MAX_DURATION_S:.0f}]s"
        )

    wav_bytes = await _run_ffmpeg(
        ["-i", "pipe:0", "-ac", "1", "-ar", str(TARGET_SAMPLE_RATE), "-f", "wav", "pipe:1"],
        data,
    )

    voice_id = _unique_id(engine_id, name, models_root)
    d = voices_dir(engine_id, models_root)
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{voice_id}.wav"
    tmp = path.with_suffix(".wav.tmp")
    tmp.write_bytes(wav_bytes)
    tmp.replace(path)

    return Voice(id=voice_id, name=name.strip(), user_uploaded=True)


def list_stored_voices(engine_id: str, models_root: str | Path = "/models") -> list[Voice]:
    d = voices_dir(engine_id, models_root)
    if not d.exists():
        return []
    return [
        Voice(id=wav_path.stem, name=_display_name(wav_path.stem), user_uploaded=True)
        for wav_path in sorted(d.glob("*.wav"))
    ]


def delete_voice(engine_id: str, voice_id: str, models_root: str | Path = "/models") -> bool:
    """Deletes a user-uploaded clip. Returns False if it doesn't exist.
    Shipped clips never live under `models_root`, so this can't delete one."""
    path = voices_dir(engine_id, models_root) / f"{voice_id}.wav"
    if not path.exists():
        return False
    path.unlink()
    return True


def voice_clip_path(engine_id: str, voice_id: str, models_root: str | Path = "/models") -> Path | None:
    """Resolves an uploaded voice id to its stored WAV path, or None if it's
    not a user upload (the caller should then check its own shipped clips)."""
    path = voices_dir(engine_id, models_root) / f"{voice_id}.wav"
    return path if path.exists() else None
