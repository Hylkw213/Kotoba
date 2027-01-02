"""What is in the audio files of a recording. Blocking: runs ffprobe."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.services.recording_parts import COVER

EXTENSIONS = (".mp3", ".m4b", ".m4a", ".mp4", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wav", ".wma", ".webm", ".mka", ".aiff", ".aif")
# Audible's own formats: locked to an account.
LOCKED = (".aax", ".aaxc", ".aa")
MIN_CHAPTER_S = 0.1


class Unusable(ValueError):
    """The message is for the user."""


@dataclass
class AudioFile:
    name: str
    duration_s: float
    folder: str = ""  # the folders it was chosen in, "Emma/CD 1"
    title: str = ""
    album: str = ""
    author: str = ""
    narrator: str = ""
    language: str = ""
    track: int | None = None
    disc: int | None = None
    has_cover: bool = False
    estimated: bool = False  # its length is a guess: the file doesn't say it
    chapters: list[tuple[float, str]] = field(default_factory=list)  # (start in the file, title)

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


def check_name(name: str) -> None:
    low = name.lower()
    if low.endswith(LOCKED):
        raise Unusable(
            f"{name} is locked by Audible, so Kotoba can't read it. An audiobook without that lock (MP3, M4B, ...) works."
        )
    if not low.endswith(EXTENSIONS):
        raise Unusable(f"{name} isn't an audio file Kotoba knows. MP3, M4B, M4A, Opus, Ogg, FLAC and WAV work.")


def _number(text: str) -> int | None:
    m = re.match(r"\s*(\d+)", text or "")
    return int(m[1]) if m else None


def _measure(path: Path) -> float:
    """How long a file is that doesn't say so itself: all of it is decoded. 0
    when it has no sound (ffprobe also takes other files for an MP3)."""
    try:
        done = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
                "-protocol_whitelist", "file,pipe", "-i", str(path), "-map", "0:a:0", "-f", "null", "-",
            ],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=900, start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    times = re.findall(rb"^out_time_us=(\d+)", done.stdout, re.M)
    return int(times[-1]) / 1e6 if done.returncode == 0 and times else 0.0


def probe(path: Path, name: str) -> AudioFile:
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "warning", "-protocol_whitelist", "file,pipe", "-show_format", "-show_streams",
                "-show_chapters", "-of", "json", str(path),
            ],
            capture_output=True, timeout=120, start_new_session=True,
        )
        data, errors = json.loads(out.stdout or b"{}"), out.stderr or b""
    except (OSError, subprocess.SubprocessError, ValueError):
        data, errors = {}, b""
    streams = data.get("streams") or []
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if audio is None:
        raise Unusable(f"{name} can't be read: it is damaged, or has no sound.")
    if audio.get("codec_tag_string") in ("drms", "aavd"):
        raise Unusable(f"{name} is locked by the shop it came from, so Kotoba can't read it.")
    info = data.get("format") or {}
    tags = {k.lower(): str(v).strip() for k, v in {**(audio.get("tags") or {}), **(info.get("tags") or {})}.items()}
    try:
        duration = float(info.get("duration") or audio.get("duration") or 0)
    except ValueError:
        duration = 0.0
    if duration <= 0 and (duration := _measure(path)) <= 0:
        raise Unusable(f"{name} can't be read: it is damaged, or has no sound.")
    chapters = []
    for c in data.get("chapters") or []:
        start, end = float(c.get("start_time") or 0), float(c.get("end_time") or 0)
        # A file cut out of a longer one can have marks left that are past its end.
        if min(end, duration) - start >= MIN_CHAPTER_S:
            chapters.append((start, str((c.get("tags") or {}).get("title") or "").strip()))
    language = tags.get("language", "")
    return AudioFile(
        name=name, duration_s=duration,
        title=tags.get("title", ""), album=tags.get("album", ""),
        author=tags.get("album_artist") or tags.get("artist", ""),
        # Where audiobook shops and tools put who reads it.
        narrator=tags.get("narrator") or tags.get("narratedby") or tags.get("composer", ""),
        language="" if language == "und" else language,
        track=_number(tags.get("track", "")), disc=_number(tags.get("disc", "")),
        estimated=b"Estimating duration" in errors,
        has_cover=any(s.get("codec_type") == "video" for s in streams),
        chapters=chapters,
    )


def natural(name: str) -> list[Any]:
    """"Part 10" after "Part 9"."""
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", name.casefold()) if x]


def in_order(files: Sequence[AudioFile], paths: Sequence[str] = ()) -> list[int]:
    """Which file comes when: by track number when every file has its own,
    else by name. `paths`: the names with their folders ("Disc 2/01.mp3")."""
    at = range(len(files))
    numbers = [(f.disc or 0, f.track) for f in files]
    if all(t is not None for _, t in numbers) and len(set(numbers)) == len(files):
        return sorted(at, key=lambda i: (numbers[i][0], numbers[i][1] or 0))
    return sorted(at, key=lambda i: natural((paths or [f.name for f in files])[i]))


_NUMBERED = re.compile(r"^[\s\d._-]*$")


def _from_name(name: str) -> str:
    """"03 - The Storm.mp3" -> "The Storm"; "" when a name says nothing."""
    stem = name.rsplit(".", 1)[0].replace("_", " ")
    stem = re.sub(r"^\s*\d+\s*[-.)]*\s*", "", stem).strip()
    return "" if _NUMBERED.match(stem) else stem


def _without_common(titles: list[str]) -> list[str]:
    """"Emma, chapter 1", "Emma, chapter 2" -> "chapter 1", "chapter 2"."""
    if len(titles) < 2:
        return titles
    words = [t.split(" ") for t in titles]
    n = 0
    while all(len(w) > n + 1 for w in words) and len({w[n] for w in words}) == 1:
        n += 1
    while n and words[0][n - 1].lower() in ("chapter", "part", "book", "section", "stave"):
        n -= 1
    return [" ".join(w[n:]).lstrip("-:, ").strip() or t for w, t in zip(words, titles, strict=True)]


# "CD 1", "Track 04", "01": names that only count.
_COUNTS = re.compile(r"(?i)^[\s\d._-]*(?:(?:audio[\s_-]*)?track|cd|dis[ck]|part|chapter|file)?[\s\d._-]*$")


def _folders(f: AudioFile) -> list[str]:
    return [p for p in f.folder.replace("\\", "/").split("/") if p.strip() not in ("", ".", "..")]


def _per_folder(files: Sequence[AudioFile], titles: list[str]) -> list[str]:
    """"01" of every disc -> "CD 1, 01", "CD 2, 01"."""
    folders = [_folders(f) for f in files]
    if len({*titles}) == len(titles) or not any(titles) or len({tuple(p) for p in folders}) < 2:
        return titles
    return [", ".join(x for x in (p[-1] if p else "", t) if x) for p, t in zip(folders, titles, strict=True)]


def chapters_of(files: Sequence[AudioFile]) -> list[tuple[int, float, str]]:
    """`(file, start in it, title)` of every chapter. The chapters in the
    files when there are any, else every file is one."""
    inside = [list(f.chapters) for f in files]
    if len(files) > 1 and inside[0] and all(c == inside[0] for c in inside[1:]):
        # Every file has the list of the whole book: of no use here.
        inside = [[] for _ in files]
    if any(len(c) > 1 for c in inside):
        out = []
        for i, chapters in enumerate(inside):
            starts = chapters or [(0.0, files[i].title or _from_name(files[i].name))]
            out += [(i, start, title) for start, title in starts]
        return out
    if len(files) == 1:
        return [(0, 0.0, "")]
    titles = [f.title for f in files]
    if len({*titles}) < len(titles) or not all(titles):
        titles = [_from_name(f.name) for f in files]
    return [(i, 0.0, t) for i, t in enumerate(_per_folder(files, _without_common(titles)))]


def title_of(files: Sequence[AudioFile]) -> tuple[str, str]:
    """The book's title and author, as far as the files say."""
    first = files[0]
    title = first.album or (first.title if len(files) == 1 else "")
    if not title:
        names = [f.name.rsplit(".", 1)[0] for f in files]
        common = names[0]
        for n in names[1:]:
            while not n.startswith(common):
                common = common[:-1]
        # "Emma - Part 0" is left of "Emma - Part 01", "Emma - Part 02".
        title = re.sub(r"(?i)(?:[\s\-.,(]+(?:part|chapter|track|disc|cd|file))?[\s\-.,(]*\d*$", "", common.replace("_", " ")).strip() or names[0]
        if _COUNTS.match(title):
            # Copied from CDs ("Emma/CD 1/Track 01.mp3"): the folder says it.
            shared = [p[0] for p in zip(*map(_folders, files), strict=False) if len({*p}) == 1]
            title = next((p for p in reversed(shared) if not _COUNTS.match(p)), title)
    return title, first.author


def save_cover(path: Path, doc_dir: Path) -> bool:
    """The picture in an audio file as the book's `cover.jpg`. Another copy
    stays with the recording, for when the cover is made again (`covers.py`)."""
    target, tmp = doc_dir / COVER, doc_dir / f"{COVER}.tmp"
    try:
        done = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-protocol_whitelist", "file,pipe", "-i", str(path),
                "-map", "0:v:0", "-frames:v", "1", "-vf", "scale='min(600,iw)':-2", "-q:v", "3", "-f", "mjpeg", str(tmp),
            ],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60, start_new_session=True,
        ).returncode == 0 and tmp.stat().st_size > 0
        if done:
            tmp.replace(target)
            shutil.copyfile(target, doc_dir / "cover.jpg")
        return done
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        tmp.unlink(missing_ok=True)
