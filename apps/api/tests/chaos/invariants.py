"""What must hold for a document's audio once the scheduler has gone quiet,
whatever went wrong on the way. Shared by every chaos test so they all mean
the same thing by "a bug" (see `docs/chaos-testing-plan.md`).

Read-only on purpose: `audio_store.status()` deletes stale pairs as a side
effect, so the file checks here read the files directly.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import aiosqlite

from app.config import get_docs_dir
from app.services import audio_store, chunk_store

SETTLED = {"ready", "degraded", "failed"}


async def check_doc(
    db: aiosqlite.Connection, doc_id: str, engine_id: str, voice_id: str, speed: float = 1.0,
    *, probe_audio: bool = True, require_complete: bool = True, ignore: frozenset[str] = frozenset(),
) -> list[str]:
    """Every invariant violation for one document's audio, as readable
    strings (empty when all hold). Chunk ids in `ignore` are skipped.
    `require_complete=False` for a book that
    may legitimately not be generated (yet): parts without a row or still
    `pending` are fine then, a part left `synthesizing` is not."""
    problems: list[str] = []
    chunks = chunk_store.load_chunks_sync(doc_id)
    rows = {
        r["chunk_id"]: r
        for r in await db.execute_fetchall(
            "SELECT * FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=?",
            (doc_id, engine_id, voice_id, speed),
        )
    }

    for chunk in chunks:
        cid = chunk["id"]
        if cid in ignore:  # the caller has already accounted for this one
            continue
        row = rows.get(cid)
        status = row["status"] if row is not None else None
        opath = audio_store.opus_path(doc_id, engine_id, voice_id, speed, cid)
        jpath = audio_store.json_path(doc_id, engine_id, voice_id, speed, cid)
        files = opath.exists(), jpath.exists()

        # 1. No stuck work.
        if status not in SETTLED and (require_complete or status == "synthesizing"):
            problems.append(f"{cid}: not settled (status={status!r}, files={files})")

        # 6. A failure says why.
        if status == "failed" and not (row["error"] or "").strip():
            problems.append(f"{cid}: failed without an error message")

        # 3. DB and disk agree.
        if status in ("ready", "degraded"):
            if files != (True, True):
                problems.append(f"{cid}: {status} but files on disk are {files}")
                continue
            problems += _check_pair(cid, chunk, row, opath, jpath, probe_audio)
        elif any(files):
            # The scheduler never redoes a chunk whose audio exists, so
            # audio under a non-ready row means the book never completes
            # (or plays audio the DB says isn't there).
            problems.append(f"{cid}: status={status!r} but files exist {files}")

    # 2. No temp files left behind.
    doc_dir = get_docs_dir() / doc_id
    if doc_dir.exists():
        for p in doc_dir.rglob("*.tmp"):
            problems.append(f"leftover temp file {p.relative_to(doc_dir)}")

    known = {c["id"] for c in chunks}
    for cid in rows:
        if cid not in known:
            problems.append(f"{cid}: chunk_audio row for a chunk the document doesn't have")
    return problems


def _check_pair(
    cid: str, chunk: dict[str, Any], row: Any, opath: Path, jpath: Path, probe_audio: bool
) -> list[str]:
    problems: list[str] = []
    try:
        sidecar = audio_store.unpack_sidecar(json.loads(jpath.read_text(encoding="utf-8")))
    except (OSError, ValueError) as exc:
        return [f"{cid}: sidecar unreadable: {exc}"]
    if sidecar.get("text_hash") != chunk.get("text_hash"):
        problems.append(f"{cid}: sidecar is for other text ({sidecar.get('text_hash')!r})")
    dur = sidecar.get("duration_s")
    if not isinstance(dur, (int, float)) or dur <= 0:
        problems.append(f"{cid}: sidecar duration {dur!r}")
    # the sidecar keeps 4 decimals (pack_sidecar), the DB the full float
    elif row["duration_s"] is not None and abs(row["duration_s"] - dur) > 1e-3:
        problems.append(f"{cid}: DB duration {row['duration_s']} != sidecar {dur}")
    text_len = len(chunk.get("text") or "")
    prev_end = -1.0
    for w in sidecar.get("words") or []:
        s, e = w.get("s"), w.get("e")
        if s is None or e is None or s < 0 or e < s or (isinstance(dur, (int, float)) and e > dur + 0.05):
            problems.append(f"{cid}: word timing out of range {w}")
            break
        if s < prev_end - 1e-6:
            problems.append(f"{cid}: word timings go backwards at {w}")
            break
        prev_end = e
        cs, ce = w.get("char_start"), w.get("char_end")
        if cs is not None and ce is not None and not (0 <= cs <= ce <= text_len):
            problems.append(f"{cid}: word char range {cs}..{ce} outside text of {text_len}")
            break

    data = opath.read_bytes()
    if not data.startswith(b"OggS"):
        problems.append(f"{cid}: audio is not an Ogg file ({len(data)} bytes)")
    elif probe_audio and shutil.which("ffprobe"):
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(opath)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        try:
            probed = float(out.stdout.strip())
        except ValueError:
            problems.append(f"{cid}: ffprobe can't read the audio: {out.stderr.strip()[:200]}")
        else:
            if isinstance(dur, (int, float)) and abs(probed - dur) > 0.25:
                problems.append(f"{cid}: audio is {probed:.2f}s, sidecar says {dur:.2f}s")
    return problems

