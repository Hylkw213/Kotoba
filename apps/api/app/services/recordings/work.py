"""What is done for a recording in a process of its own (`learning/worker.py`):
listening to it (`listen`), and cutting the parts of a book from it (`fit`)."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.services.audio_parts import pack_sidecar
from app.services.learning.worker import failure_text
from app.services.recording_parts import ENGINE_ID, PLACED, still_fits, text_mark
from app.services.recordings import hear, match, track

CUT = "cut.tmp"  # the parts that were cut, until the api has put them in place
FRAME_S = 0.02
# An Opus packet of 20 ms of silence. A part the reader left out is a few of
# those: everything that wants a file for each part then has one.
SILENCE = b"\xf8\xff\xfe"
# A recording this long of which next to nothing is in the book is another book.
SURE_AFTER_S = 1800
NOTHING_OF_IT = 0.1
# ... unless this much of the book was heard: a story with a whole collection.
MUCH_OF_THE_BOOK = 0.5


def _track_path(folder: Path, i: int) -> Path:
    return folder / f"track-{i}.tmp"


def _whole(folder: Path, i: int) -> Path:
    """Is there when the track is complete. Not a new name for the track:
    the cutting can be reading it."""
    return folder / f"track-{i}.whole.tmp"


def _encode_all(folder: Path, files: list[str], stop: threading.Event, failed: list[str]) -> None:
    for i, name in enumerate(files):
        path, whole = _track_path(folder, i), _whole(folder, i)
        if whole.exists() and path.exists():
            continue
        path.unlink(missing_ok=True)  # one that was stopped can still be writing to its own
        try:
            done = track.encode(Path(name), path, stop)
        except OSError as exc:  # a full disk, for example
            failed.append(f"{failure_text(exc)}.")
            return
        if stop.is_set():
            return
        if not done:
            failed.append(name)
            return
        whole.touch()


def _encoding(folder: Path, files: list[str]) -> tuple[threading.Thread, threading.Event, list[str]]:
    stop, failed = threading.Event(), []
    thread = threading.Thread(target=_encode_all, args=(folder, files, stop, failed), daemon=True)
    thread.start()
    return thread, stop, failed


def remove_tracks(folder: Path) -> None:
    for path in sorted(folder.glob("track-*.tmp"), key=lambda p: ".whole" not in p.name):
        path.unlink(missing_ok=True)


def listen(
    folder: str, files: list[str], names: list[str], model_dir: str, language: str | None, report: Callable[..., None]
) -> dict[str, Any]:
    """Listens to the recording, and meanwhile makes the Opus its parts are
    cut from."""
    out = Path(folder)
    thread, stop, failed = _encoding(out, files)
    try:
        done = hear.hear(folder, files, model_dir, language, report)
        thread.join()
    except hear.CantRead as exc:
        said = str(exc)
        for path, name in zip(files, names, strict=True):  # the user's own name for it
            said = said.replace(Path(path).name, name)
        raise hear.CantRead(said) from None
    finally:
        stop.set()
        thread.join(5)
    if failed:
        raise hear.CantRead(
            f"{names[files.index(failed[0])]} can't be read: it is damaged." if failed[0] in files else failed[0]
        )
    return done


class _Master:
    """All files of the recording as one row of packets."""

    def __init__(self, folder: Path, starts: list[int]) -> None:
        self.starts = starts
        self.tracks: list[tuple[track.Track, bool]] = []
        for i in range(len(starts)):
            path = _track_path(folder, i)
            if not path.exists():
                break
            whole = _whole(folder, i).exists()  # before reading: then that gets all of it
            t = track.Track(path)
            t.read_on()
            self.tracks.append((t, whole))

    def _pieces(self, lo: int, hi: int) -> list[tuple[int, int, int]]:
        out = []
        for i, begin in enumerate(self.starts):
            end = self.starts[i + 1] if i + 1 < len(self.starts) else hi
            a, b = max(lo, begin), min(hi, end)
            if a < b:
                out.append((i, a - begin, b - begin))
        return out

    def part(self, start: int, end: int) -> tuple[bytes, float] | None:
        """The part and its length, or None when it isn't encoded that far yet."""
        pieces = self._pieces(start, end)
        for i, _, b in pieces:
            if i >= len(self.tracks) or not (self.tracks[i][1] or self.tracks[i][0].count > b):
                return None
        if not pieces:
            return None
        i, a, b = pieces[0]
        t = self.tracks[i][0]
        first = max(0, a - track.PREROLL)
        skip = (a - first) * track.FRAME_SAMPLES + t.pre_skip
        # One packet more: the encoder's delay puts the end in there.
        packets = t.packets(first, b + (len(pieces) == 1))
        for n, (i, a, b) in enumerate(pieces[1:], 2):
            packets += self.tracks[i][0].packets(a, b + (len(pieces) == n))
        samples = min((end - start) * track.FRAME_SAMPLES, len(packets) * track.FRAME_SAMPLES - skip)
        if samples <= 0:  # a few frames at the very end that the encoder didn't make
            return silent_part()
        return track.build(packets, skip, samples), samples / 48000


def silent_part() -> tuple[bytes, float]:
    samples = track.SILENCE_FRAMES * track.FRAME_SAMPLES
    return track.build([SILENCE] * (track.SILENCE_FRAMES + 1), 312, samples), samples / 48000


def load_placed(folder: Path) -> dict[str, Any]:
    """`parts`: {part: [start, end (frames), text hash]}; `unread`: {part: text hash}."""
    try:
        data = json.loads((folder / PLACED).read_text(encoding="utf-8"))
        return {**data, "parts": dict(data["parts"]), "unread": dict(data["unread"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"parts": {}, "unread": {}}


def book_heard(match: dict[str, Any]) -> float:
    """The share of the book's words that were heard, without the parts that are
    only taken to be read because they lie between two that are."""
    return match["share_of_book"] * match["words_heard"]


def fit(
    doc_dir: str, folder: str, files: list[str], voice_id: str, chapters: list[tuple[int, float, str]], complete: bool,
    sure: bool, report: Callable[..., None],
) -> dict[str, Any]:
    """Works out which part of the book each stretch of the recording is, and
    writes the parts that are new or changed to `cut.tmp/`. The api puts them in
    place (`jobs`). `complete=False`: the rest is still being listened to. `sure`:
    it was found to be this book before."""
    began = time.monotonic()
    book, out = Path(doc_dir), Path(folder)
    chunks = sorted(json.loads((book / "chunks.json").read_text(encoding="utf-8")), key=lambda c: c["index"])
    heard = hear.load_heard(out)
    words = [w for line in heard for w in line["words"]]
    levels = hear.load_levels(out)[: round(heard[-1]["to"] * hear.FRAMES_PER_S) if heard else 0]
    starts = hear.load_starts(out)
    file_starts = starts[: len(files)]
    breaks = sorted({
        *file_starts[1:],
        *(file_starts[i] + round(s * hear.FRAMES_PER_S) for i, s, _ in chapters if s > 0 and i < len(file_starts)),
    })
    found = match.place_parts(chunks, words, levels, complete=complete, breaks=breaks)
    share = found.speech_used / max(1, len(words)) if complete else found.share_of_speech
    summary = {
        "share_of_speech": round(share, 3), "share_of_book": round(found.share_of_book, 3),
        "words_heard": round(found.words_heard / found.words, 3) if found.words else 0.0,
        "unread": len(found.unread), "parts": len(found.parts), "extra": found.extra[:50],
    }
    heard_s = heard[-1]["to"] if heard else 0.0
    other_book = (
        not complete and not sure and heard_s >= SURE_AFTER_S and found.speech_used < NOTHING_OF_IT * len(words)
        and book_heard(summary) < MUCH_OF_THE_BOOK
    )

    by_id = {c["id"]: c for c in chunks}
    placed = load_placed(out)
    audio = book / "audio" / ENGINE_ID / voice_id / "1.0"
    there = {p.name for p in audio.iterdir()} if audio.is_dir() else set()
    now: dict[str, list[Any]] = {p.id: [p.start, p.end, by_id[p.id].get("text_hash")] for p in found.parts}
    unread = {i: by_id[i].get("text_hash") for i in found.unread}

    def is_there(part: str) -> bool:
        return f"{part}.opus" in there and f"{part}.json" in there

    to_cut = [p for p in found.parts if not is_there(p.id) or placed["parts"].get(p.id) != now[p.id]]
    # Only pronounced differently by now: the same sound.
    same = {p.id: audio for p in to_cut if is_there(p.id) and placed["parts"].get(p.id, [])[:2] == now[p.id][:2]}
    to_silence = [i for i in found.unread if not is_there(i) or placed["unread"].get(i) != unread[i]]
    result: dict[str, Any] = {"match": summary, "other_book": other_book, "parts": [], "placed": None, "missing": 0}
    if other_book:
        return result
    cut = out / CUT
    cut.mkdir(exist_ok=True)
    for left in cut.iterdir():
        left.unlink(missing_ok=True)

    for part, where in same.items():
        try:
            sidecar = json.loads((where / f"{part}.json").read_text(encoding="utf-8"))
            opus = (where / f"{part}.opus").read_bytes()
        except (OSError, ValueError):
            continue
        if not still_fits(sidecar, by_id[part]):
            continue
        (cut / f"{part}.opus").write_bytes(opus)
        (cut / f"{part}.json").write_text(
            json.dumps({**sidecar, "text_hash": now[part][2]}, separators=(",", ":"), ensure_ascii=False), encoding="utf-8"
        )
        result["parts"].append(part)
    to_cut = [p for p in to_cut if p.id not in set(result["parts"])]

    master: _Master | None = None
    if to_cut:
        master = _Master(out, file_starts)
        if complete and (len(master.tracks) < len(files) or not all(whole for _, whole in master.tracks)):
            # Cut before, and removed since: made once more.
            thread, _, failed = _encoding(out, files)
            while thread.is_alive():
                thread.join(1)
                report("encoding", 0.0)
            if failed:
                raise hear.CantRead("The recording's files can't be read any more." if failed[0] in files else failed[0])
            master = _Master(out, file_starts)

    def write(part: str, opus: bytes, seconds: float, part_words: list[dict[str, Any]], unread_part: bool) -> None:
        chunk = by_id[part]
        (cut / f"{part}.opus").write_bytes(opus)
        (cut / f"{part}.json").write_text(pack_sidecar({
            "chunk_id": part, "engine_id": ENGINE_ID, "voice_id": voice_id, "speed": 1.0, "duration_s": seconds,
            "timing_source": "aligned", "words": part_words, "text_hash": chunk.get("text_hash"), "degraded": False,
            "meta": {"gen_time_s": 0.0, "text": text_mark(chunk["text"]), "unread": unread_part},
        }), encoding="utf-8")
        result["parts"].append(part)

    for n, p in enumerate(to_cut):
        assert master is not None
        made = master.part(p.start, p.end)
        if made is None:
            # Not encoded yet: the next time.
            result["missing"] += 1
            del now[p.id]
            continue
        write(p.id, *made, [w for w in p.words if w["s"] <= made[1]], False)
        if n % 50 == 0:
            report("cutting", 100.0 * n / len(to_cut))
    for i in to_silence:
        write(i, *silent_part(), [], True)
    result["placed"] = {"parts": now, "unread": unread, "until": found.until_part}
    result["seconds"] = round(time.monotonic() - began, 2)
    return result
