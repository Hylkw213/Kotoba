"""`GET .../audio/{chunk_id}.opus|.webm|.json` and the `synthesis/*` control
endpoints, per the pinned M3 API contract (`.webm` added in M10.1 for
MediaSource playback -- a lazy `-c:a copy` remux of `.opus`, same
readiness contract, see `get_chunk_webm`).

`.opus`/`.webm` (continuous playback) are served with trailing silence
(`chunk_pause`), so `/audio/durations` and the `.json` route's
`playback_duration_s` add the same pause; the word timings stay unpadded.

Readiness for a chunk is decided by `audio_store.status()` (the on-disk
file + text_hash check — ground truth, robust to restarts) for the 200 vs
not-ready branch; the `chunk_audio` DB row supplies the finer-grained
`pending`/`synthesizing`/`failed` distinction for the 404 body and the 410
(gave up) branch.
"""

from __future__ import annotations

import asyncio
import json
import struct
from collections import OrderedDict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.config import get_docs_dir
from app.db import Database
from app.models import VoiceId, is_valid_voice_id
from app.services.documents import fetch_doc_row, skip_kinds, with_skipped, with_skipped_sync
from app.services import audio_store, chunk_pause, chunk_store, generation, mixed_voices, word_stops
from app.services.background import track_acquire
from app.services.engines import EngineManager
from app.services.scheduler import TRANSIENT_ERROR_PREFIX
from app.json_body import StrictJSONRoute

# `e` (engine id) and `v` (voice id) end up as path segments under
# data/docs/<doc>/audio/ (audio_store.chunk_audio_dir), so they are
# validated once here: `e` must be a configured engine, `v` a valid voice
# id (`models.is_valid_voice_id`).


def valid_engine_opt(request: Request, e: str | None = Query(None)) -> str | None:
    if e is not None and e not in request.app.state.engines.configs:
        raise HTTPException(422, "unknown engine id")
    return e


def valid_engine(request: Request, e: str = Query(...)) -> str:
    valid_engine_opt(request, e)
    return e


def valid_voice_opt(v: str | None = Query(None)) -> str | None:
    if v is not None and not is_valid_voice_id(v):
        raise HTTPException(422, "invalid voice id")
    return v


def valid_voice(v: str = Query(...)) -> str:
    valid_voice_opt(v)
    return v


router = APIRouter(route_class=StrictJSONRoute, prefix="/api/docs/{doc_id}", tags=["audio"])


class ChunkDurationsResponse(BaseModel):
    base_speed: float
    durations: list[float | None]
    # Seconds of audio this engine makes per second here; None = not known.
    synth_speed_x: float | None = None


class PreparedVoice(BaseModel):
    engine_id: str
    voice_id: str
    duration_s: float


class PreparedVoicesResponse(BaseModel):
    voices: list[PreparedVoice]


class ChapterSynthesisProgress(BaseModel):
    chapter_id: str
    total: int
    ready: int


class SynthesisProgressResponse(BaseModel):
    engine_id: str
    voice_id: str
    total: int
    ready: int
    degraded: int
    failed: int
    pending: int
    synthesizing: int
    fraction: float
    per_chapter: list[ChapterSynthesisProgress]

_CACHE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}
# Padded audio depends on the neighbouring chunks (gap, skip settings) which
# the URL does not encode, so it revalidates (ETag/Last-Modified) instead.
_PADDED_CACHE_HEADERS = {"Cache-Control": "no-cache"}


def _strip_transient_tag(error: str | None) -> str | None:
    """Never expose the internal `TRANSIENT_ERROR_PREFIX` bookkeeping tag
    (see `services/scheduler/`) in a client-facing error string."""
    if error and error.startswith(TRANSIENT_ERROR_PREFIX):
        return error[len(TRANSIENT_ERROR_PREFIX):]
    return error


async def _load_chunk(doc_id: str, chunk_id: str) -> dict:
    try:
        chunk = await chunk_store.chunk_by_id(doc_id, chunk_id)
    except FileNotFoundError:
        raise HTTPException(404, f"document {doc_id!r} has no chunks yet") from None
    if chunk is None:
        raise HTTPException(404, f"chunk {chunk_id!r} not found")
    return chunk


# doc_id -> (signature, pauses). Every `.opus`/`.webm`/`.json` request needs
# its chunk's pause, and working it out means parsing the whole multi-MB
# `text.json` and sorting every chunk; doing that per request blocked the
# event loop for tens of ms each time and made phone downloads crawl. The
# signature covers everything the result depends on, so a re-extraction or
# a skip-setting change is picked up on the next request.
_TAIL_PAUSES_MAX = 16
_tail_pause_cache: OrderedDict[str, tuple[tuple, dict[str, int]]] = OrderedDict()


def _file_sig(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _compute_tail_pauses(doc_id: str, by_kind: dict[str, bool], chunks: list[dict]) -> dict[str, int]:
    flagged = with_skipped_sync(doc_id, by_kind, chunks)
    return chunk_pause.tail_pauses_ms(flagged, {c["id"] for c in flagged if c["skipped"]})


async def _tail_pauses(request: Request, doc_id: str) -> dict[str, int]:
    """`chunk_pause.tail_pauses_ms` for the document, with chunks the reader
    skips (same rule as `GET /chunks`) left out as "the next chunk". Cached
    (see `_tail_pause_cache`); the returned dict is shared, read-only."""
    db = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    try:
        chunks = await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        raise HTTPException(404, f"document {doc_id!r} has no chunks yet") from None
    by_kind = await skip_kinds(db, row)
    doc_dir = get_docs_dir() / doc_id
    sig = (
        _file_sig(doc_dir / "chunks.json"),
        _file_sig(doc_dir / "text.json"),
        tuple(sorted(by_kind.items())),
    )
    hit = _tail_pause_cache.get(doc_id)
    if hit is not None and hit[0] == sig:
        _tail_pause_cache.move_to_end(doc_id)
        return hit[1]
    pauses = await asyncio.to_thread(_compute_tail_pauses, doc_id, by_kind, chunks)
    _tail_pause_cache[doc_id] = (sig, pauses)
    _tail_pause_cache.move_to_end(doc_id)
    while len(_tail_pause_cache) > _TAIL_PAUSES_MAX:
        _tail_pause_cache.popitem(last=False)
    return pauses


async def _not_ready_response(
    request: Request, doc_id: str, chunk_id: str, engine_id: str, voice_id: str, speed: float
) -> Response:
    db = request.app.state.db
    row = await audio_store.get_chunk_audio(db, doc_id, chunk_id, engine_id, voice_id, speed)
    db_status = row["status"] if row else "pending"
    # Invalidate the chunk from the ready cache so it gets re-synthesized if its
    # files were deleted (e.g., via prune or manual deletion)
    request.app.state.scheduler.forget_chunk(doc_id, chunk_id)
    if db_status == "failed":
        error = row["error"] if row else None
        if error and error.startswith(TRANSIENT_ERROR_PREFIX):
            # This chunk gave up because the engine was unreachable/erroring
            # (see `Scheduler._record_transient_failure`), not because of a
            # permanent 4xx input problem. If the engine is reachable again,
            # `Scheduler.reset_failed_for_engine` (wired to `EngineManager`'s
            # unreachable/error -> ready transition) will flip this row back
            # to `pending` and re-queue it shortly — tell the client to keep
            # polling instead of surfacing a permanent 410 for an outage
            # that has already ended.
            engines: EngineManager = request.app.state.engines
            cached = engines.get_cached(engine_id)
            reachable = bool(cached) and cached.get("availability") not in ("unreachable", "error")
            if reachable:
                # Match whatever `Scheduler._maybe_rearm_transient_failures`
                # is actually waiting out for this chunk (see
                # `Scheduler.transient_retry_after_s`) instead of a fixed
                # guess, so the client's poll cadence tracks reality.
                retry_after = request.app.state.scheduler.transient_retry_after_s(
                    doc_id, chunk_id, engine_id, voice_id, speed
                )
                return JSONResponse(
                    {"status": "pending"}, status_code=404, headers={"Retry-After": str(retry_after)}
                )
        return JSONResponse({"status": "failed", "error": _strip_transient_tag(error)}, status_code=410)
    body_status = db_status if db_status in ("pending", "synthesizing") else "pending"
    return JSONResponse({"status": body_status}, status_code=404, headers={"Retry-After": "2"})


async def _ready_durations(
    db: Database, chunks: list[dict[str, Any]], doc_id: str, e: str, v: str
) -> dict[str, float]:
    """Base-speed seconds of audio per chunk id, for the parts of `chunks`
    whose audio really exists in this voice."""
    # File status is ground truth for "generated": a stale `ready` row whose
    # audio was deleted (cache cleared/pruned) must not report a duration, or
    # the seek bar draws audio that does not exist. Checked off the event
    # loop.
    readiness = await audio_store.file_status_map(chunks, doc_id, e, v, audio_store.BASE_SPEED)

    rows = await db.execute_fetchall(
        "SELECT chunk_id, duration_s FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? "
        "AND speed=? AND status IN ('ready','degraded') AND duration_s IS NOT NULL",
        (doc_id, e, v, audio_store.BASE_SPEED),
    )
    base_duration = {r["chunk_id"]: float(r["duration_s"]) for r in rows}

    # Legacy fallback: only a derived (speed > 1.0) variant exists; back-compute
    # the base-speed duration, provided that variant's file is still there.
    cur = await db.execute(
        "SELECT chunk_id, duration_s, speed FROM chunk_audio WHERE doc_id=? AND engine_id=? AND voice_id=? "
        "AND speed > ? AND status IN ('ready','degraded') AND duration_s IS NOT NULL ORDER BY speed",
        (doc_id, e, v, audio_store.BASE_SPEED),
    )
    derived_rows: dict[str, tuple[float, float]] = {}
    for r in await cur.fetchall():
        derived_rows.setdefault(r["chunk_id"], (float(r["duration_s"]), float(r["speed"])))

    def _derived_durations() -> dict[str, float]:
        out: dict[str, float] = {}
        for cid, (dur, spd) in derived_rows.items():
            if cid in readiness and cid not in base_duration and audio_store.opus_path(doc_id, e, v, spd, cid).exists():
                out[cid] = dur * spd
        return out

    derived = await asyncio.to_thread(_derived_durations) if derived_rows else {}

    return {
        **derived,
        **{cid: d for cid, d in base_duration.items() if readiness.get(cid) == "ready"},
    }


@router.get("/audio/durations")
async def get_chunk_durations(
    doc_id: str,
    request: Request,
    e: str = Depends(valid_engine),
    v: str = Depends(valid_voice),
) -> ChunkDurationsResponse:
    """Fetch real base-speed (1.0x) chunk durations, indexed by chunk index.

    Returns durations for chunks that have been synthesized at the base speed,
    and falls back to back-computing from derived-speed rows if available.
    Chunks with no audio at any speed get null in the durations array.
    """
    await fetch_doc_row(request.app.state.db, doc_id)
    try:
        chunks = await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        raise HTTPException(404, f"document {doc_id!r} has no chunks yet") from None
    # Sort by index to ensure correct ordering
    chunks_by_index = sorted(chunks, key=lambda c: c.get("index", 0))

    ready = await _ready_durations(request.app.state.db, chunks_by_index, doc_id, e, v)

    # Continuous playback serves each chunk with trailing silence, so its
    # playable length is the audio plus that pause.
    pauses = await _tail_pauses(request, doc_id)

    durations: list[float | None] = []
    for chunk in chunks_by_index:
        cid = chunk["id"]
        d = ready.get(cid)
        durations.append(None if d is None else d + pauses.get(cid, chunk_pause.CHUNK_PAUSE_MS) / 1000.0)

    return ChunkDurationsResponse(
        base_speed=1.0, durations=durations, synth_speed_x=request.app.state.engines.synth_speed_x(e)
    )


@router.get("/audio/voices")
async def get_prepared_voices(doc_id: str, request: Request) -> PreparedVoicesResponse:
    """The voices this book already has audio in, most audio first (the
    voice picker's "Already prepared for this book"). Counted from the files
    on disk, like the durations above, so audio that was cleaned up doesn't
    count."""
    db = request.app.state.db
    await fetch_doc_row(db, doc_id)
    try:
        chunks = await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        return PreparedVoicesResponse(voices=[])
    pairs = await db.execute_fetchall(
        "SELECT DISTINCT engine_id, voice_id FROM chunk_audio WHERE doc_id=? "
        "AND status IN ('ready','degraded') AND duration_s IS NOT NULL",
        (doc_id,),
    )
    voices = []
    for engine_id, voice_id in pairs:
        ready = await _ready_durations(db, chunks, doc_id, engine_id, voice_id)
        if ready:
            voices.append(PreparedVoice(engine_id=engine_id, voice_id=voice_id, duration_s=sum(ready.values())))
    voices.sort(key=lambda p: -p.duration_s)
    return PreparedVoicesResponse(voices=voices)


class KeptVoice(BaseModel):
    engine_id: str
    voice_id: str
    parts: int


class VoiceSegment(BaseModel):
    """A stretch of the book in one voice. The indexes count all parts, and
    `end_index` is the one after the last."""

    engine_id: str
    voice_id: str
    first_chunk_id: str
    last_chunk_id: str
    first_index: int
    end_index: int
    parts: int
    # Parts still being made in this voice; the old audio plays until then.
    to_make: int


class MixedVoicesResponse(BaseModel):
    kept: list[KeptVoice]
    total_parts: int
    segments: list[VoiceSegment]
    # Indexes of the parts still being made in another voice.
    waiting: list[int]
    # Which part plays in which voice, to compare; None = all in one voice.
    mix_id: str | None = None
    # What still has to be made to have the whole book in its own voice.
    remake_parts: int = 0
    remake_seconds: float = 0.0
    error: str | None = None


class VoiceRangeUpdate(BaseModel):
    first_chunk_id: str
    last_chunk_id: str
    # Both left out: the book's own voice again.
    engine_id: str | None = None
    voice_id: VoiceId | None = None


async def _mixed_voices(request: Request, doc_id: str) -> MixedVoicesResponse:
    db = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    current = (row["engine_id"], row["voice_id"])
    chunks = await with_skipped(db, doc_id, row, await mixed_voices._chunks(doc_id))
    return MixedVoicesResponse(
        **await mixed_voices.describe(request.app, doc_id, current if all(current) else None, chunks)
    )


async def _made_again(request: Request, doc_id: str, row: Any) -> None:
    """A downloaded book that lost parts is no longer complete: it goes back
    in the queue, as after a voice change."""
    if row["audio_mode"] == "full":
        await generation.revoice(request.app, doc_id)


@router.get("/mixed-voices")
async def get_mixed_voices(doc_id: str, request: Request) -> MixedVoicesResponse:
    """Which parts of the book play in which voice (#161)."""
    return await _mixed_voices(request, doc_id)


@router.delete("/mixed-voices")
async def use_one_voice(doc_id: str, request: Request) -> MixedVoicesResponse:
    """The whole book in its own voice. What that voice has no audio for is
    made when the listener gets there."""
    async with mixed_voices.lock(request.app):
        row = await fetch_doc_row(request.app.state.db, doc_id)
        current = (row["engine_id"], row["voice_id"])
        if not all(current):
            raise HTTPException(409, "the book has no voice yet")
        await mixed_voices.set_range(request.app, doc_id, current, await mixed_voices._chunks(doc_id), None)
    await _made_again(request, doc_id, row)
    return await _mixed_voices(request, doc_id)


@router.put("/mixed-voices/range")
async def set_voice_range(doc_id: str, body: VoiceRangeUpdate, request: Request) -> MixedVoicesResponse:
    """Gives a stretch of the book another voice, made in the background."""
    voice = (body.engine_id, body.voice_id) if body.engine_id and body.voice_id else None
    if voice is None and (body.engine_id or body.voice_id):
        raise HTTPException(400, "give both engine_id and voice_id, or neither")
    if voice is not None:
        engines_mgr = request.app.state.engines
        if voice[0] not in engines_mgr.configs:
            raise HTTPException(400, f"unknown engine {voice[0]!r}")
        known = await engines_mgr.voices(voice[0])
        if known and not any(v["id"] == voice[1] for v in known):
            raise HTTPException(400, f"unknown voice {voice[1]!r} for engine {voice[0]!r}")
    db = request.app.state.db
    async with mixed_voices.lock(request.app):
        row = await fetch_doc_row(db, doc_id)
        current = (row["engine_id"], row["voice_id"])
        if not all(current):
            raise HTTPException(409, "the book has no voice yet")
        if voice is not None and voice[0] != current[0]:
            raise HTTPException(400, "a book's voices must all be of the same engine")
        chunks = await with_skipped(db, doc_id, row, await mixed_voices._chunks(doc_id))
        at = {c["id"]: i for i, c in enumerate(chunks)}
        if body.first_chunk_id not in at or body.last_chunk_id not in at:
            raise HTTPException(404, "no such part")
        chosen = chunks[at[body.first_chunk_id] : at[body.last_chunk_id] + 1]
        if voice is not None and voice != current:
            chosen = [c for c in chosen if not c["skipped"]]
        await mixed_voices.set_range(request.app, doc_id, current, chosen, voice)
    if voice is None or voice == current:
        await _made_again(request, doc_id, row)
    mixed_voices.start_making(request.app, doc_id)
    return await _mixed_voices(request, doc_id)


@router.get("/synthesis")
async def get_synthesis_progress(
    doc_id: str,
    request: Request,
    e: str | None = Depends(valid_engine_opt),
    v: str | None = Depends(valid_voice_opt),
) -> SynthesisProgressResponse:
    """How much of this document has been synthesized, at base speed 1.0
    (the only speed audio is produced at -- see `audio_store`'s module
    docstring -- so base-speed readiness IS "has this chunk been
    generated", independent of the document's own playback speed).

    `e`/`v` default to the document's current engine/voice when omitted --
    the Library/Reader progress UI's common case. Passing an (engine,
    voice) pair the document has never synthesized under (or before any
    chunk has synthesized at all) reports everything `pending`, not an
    error -- there's nothing wrong with the request, there's just no audio
    yet for that pair.
    """
    row = await fetch_doc_row(request.app.state.db, doc_id)
    engine_id = e or row["engine_id"] or ""
    voice_id = v or row["voice_id"] or ""

    db = request.app.state.db
    summary = await audio_store.synthesis_summary(db, doc_id, engine_id, voice_id)
    counts = summary["counts"]
    total = summary["total"]
    # A doc with no chunks (nothing to synthesize) reports 100% -- both
    # because it's vacuously true and so the UI's "hide the bar at 100%"
    # rule kicks in instead of showing a permanent 0% for an empty book.
    fraction = 1.0 if total == 0 else (counts["ready"] + counts["degraded"]) / total

    per_chapter = [
        ChapterSynthesisProgress(chapter_id=chapter_id, total=c["total"], ready=c["ready"])
        for chapter_id, c in summary["per_chapter"].items()
    ]

    return SynthesisProgressResponse(
        engine_id=engine_id,
        voice_id=voice_id,
        total=total,
        ready=counts["ready"],
        degraded=counts["degraded"],
        failed=counts["failed"],
        pending=counts["pending"],
        synthesizing=counts["synthesizing"],
        fraction=fraction,
        per_chapter=per_chapter,
    )


class FailedPart(BaseModel):
    chunk_id: str
    index: int
    chapter_title: str | None = None
    text: str  # the first ~300 characters of the part
    error: str | None = None
    attempts: int = 0
    updated_at: str | None = None


def _chapter_titles(doc_id: str) -> dict[str, str | None]:
    try:
        data = json.loads((get_docs_dir() / doc_id / "text.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {c["id"]: c.get("title") for c in data.get("chapters", []) if "id" in c}


@router.get("/synthesis/failures")
async def get_synthesis_failures(
    doc_id: str,
    request: Request,
    e: str | None = Depends(valid_engine_opt),
    v: str | None = Depends(valid_voice_opt),
) -> list[FailedPart]:
    """The parts of this document that gave up (`failed`) for its current
    (or the given) engine/voice, in reading order, with the stored error
    text: the Queue page's "Couldn't finish" details and copyable report."""
    db = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    engine_id = e or row["engine_id"] or ""
    voice_id = v or row["voice_id"] or ""
    rows = await db.execute_fetchall(
        "SELECT chunk_id, error, attempts, updated_at FROM chunk_audio "
        "WHERE doc_id=? AND engine_id=? AND voice_id=? AND speed=? AND status='failed'",
        (doc_id, engine_id, voice_id, audio_store.BASE_SPEED),
    )
    failed = {r["chunk_id"]: r for r in rows}
    if not failed:
        return []
    try:
        chunks = await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        chunks = []
    titles = await asyncio.to_thread(_chapter_titles, doc_id)
    out: list[FailedPart] = []
    for chunk in chunks:
        r = failed.get(chunk["id"])
        if r is None:
            continue
        out.append(FailedPart(
            chunk_id=chunk["id"],
            index=chunk["index"],
            chapter_title=titles.get(chunk.get("chapter_id", "")),
            text=(chunk.get("text") or "")[:300],
            error=_strip_transient_tag(r["error"]),
            attempts=r["attempts"],
            updated_at=r["updated_at"],
        ))
    out.sort(key=lambda p: p.index)
    return out


@router.get("/audio/{chunk_id}.opus")
async def get_chunk_opus(
    doc_id: str,
    chunk_id: str,
    request: Request,
    e: str = Depends(valid_engine),
    v: str = Depends(valid_voice),
    s: float = Query(...),
) -> Response:
    await fetch_doc_row(request.app.state.db, doc_id)
    chunk = await _load_chunk(doc_id, chunk_id)
    if audio_store.status(chunk, doc_id, e, v, s) == "ready":
        pad_ms = (await _tail_pauses(request, doc_id))[chunk_id]
        try:
            audio = await audio_store.padded_opus_bytes(doc_id, e, v, s, chunk_id, pad_ms)
        except FileNotFoundError:  # got another voice this very moment (#161)
            return await _not_ready_response(request, doc_id, chunk_id, e, v, s)
        return Response(audio, media_type="audio/ogg", headers=_PADDED_CACHE_HEADERS)
    return await _not_ready_response(request, doc_id, chunk_id, e, v, s)


@router.get("/audio/{chunk_id}.webm")
async def get_chunk_webm(
    doc_id: str,
    chunk_id: str,
    request: Request,
    e: str = Depends(valid_engine),
    v: str = Depends(valid_voice),
    s: float = Query(...),
) -> Response:
    """WebM/Opus twin of the `.opus` route above, for MediaSource playback
    (M10) -- MediaSource doesn't accept Ogg/Opus. Same readiness contract
    (`_not_ready_response`) and same trailing pause as `.opus`; cached on
    disk by `audio_store.ensure_padded` -- see its docstring."""
    await fetch_doc_row(request.app.state.db, doc_id)
    chunk = await _load_chunk(doc_id, chunk_id)
    if audio_store.status(chunk, doc_id, e, v, s) == "ready":
        pad_ms = (await _tail_pauses(request, doc_id))[chunk_id]
        for _ in range(2):  # it can get another voice this very moment (#161)
            try:
                path = await audio_store.ensure_padded(doc_id, e, v, s, chunk_id, "webm", pad_ms)
                # Read now, not while sending: it could be gone by then.
                audio = await asyncio.to_thread(path.read_bytes)
                return Response(audio, media_type="audio/webm", headers=_PADDED_CACHE_HEADERS)
            except FileNotFoundError:
                continue
    return await _not_ready_response(request, doc_id, chunk_id, e, v, s)


@router.get("/audio/{chunk_id}.json")
async def get_chunk_timings(
    doc_id: str,
    chunk_id: str,
    request: Request,
    e: str = Depends(valid_engine),
    v: str = Depends(valid_voice),
    s: float = Query(...),
    stops: bool = Query(False),
) -> Response:
    """The chunk's word timings. `stops`: with where a player can stop after
    each word (`stop`, see `word_stops`); audio made before word times were
    good enough for that gets them first, which can take a few seconds."""
    await fetch_doc_row(request.app.state.db, doc_id)
    chunk = await _load_chunk(doc_id, chunk_id)
    if audio_store.status(chunk, doc_id, e, v, s) == "ready":
        try:
            if stops:
                app = request.app.state
                meta = await word_stops.with_stops(app.db, app.engines, doc_id, chunk, e, v, s)
            else:
                meta = await asyncio.to_thread(audio_store.load_sidecar, audio_store.json_path(doc_id, e, v, s, chunk_id))
        except FileNotFoundError:
            return await _not_ready_response(request, doc_id, chunk_id, e, v, s)
        # Additive: the length of the audio the `.opus`/`.webm` routes serve
        # (audio + trailing pause), for players' seek/clock math. The words
        # and `duration_s` stay the unpadded audio.
        pad_ms = (await _tail_pauses(request, doc_id))[chunk_id]
        meta["playback_duration_s"] = float(meta.get("duration_s") or 0.0) + pad_ms / 1000.0
        return JSONResponse(meta, headers=_PADDED_CACHE_HEADERS)
    return await _not_ready_response(request, doc_id, chunk_id, e, v, s)


class BundleRequest(BaseModel):
    chunk_ids: list[str] = Field(max_length=200)


BUNDLE_MEDIA_TYPE = "application/x-kotoba-bundle"


def _bundle_frame(head: dict, audio: bytes = b"", meta: bytes = b"") -> bytes:
    """One part of a bundle: a 4-byte big-endian header length, the JSON
    header (`id`, `status`, and the byte lengths `audio`/`meta` of what
    follows it), then the audio bytes, then the meta JSON bytes."""
    h = json.dumps({**head, "audio": len(audio), "meta": len(meta)}).encode()
    return struct.pack(">I", len(h)) + h + audio + meta


def _read_meta(sidecar: dict, pad_ms: int) -> bytes:
    """The `.json` route's body: the chunk's meta plus `playback_duration_s`."""
    meta = dict(sidecar)
    meta["playback_duration_s"] = float(meta.get("duration_s") or 0.0) + pad_ms / 1000.0
    return json.dumps(meta, separators=(",", ":"), ensure_ascii=False).encode()


def _read_part(
    doc_id: str, e: str, v: str, s: float, cid: str, pad_ms: int, silence: list[bytes] | None
) -> tuple[bytes | None, bytes]:
    """Padded audio (None: pad it with `ensure_padded`) and meta of a ready
    chunk, in one trip off the event loop."""
    part = audio_store.read_part(audio_store.opus_path(doc_id, e, v, s, cid))
    if not part.sidecar:
        raise FileNotFoundError(audio_store.json_path(doc_id, e, v, s, cid))
    meta = _read_meta(part.sidecar, pad_ms)
    audio = (
        audio_store.padded_opus_bytes_sync(doc_id, e, v, s, cid, pad_ms, silence, part)
        if silence is not None
        else None
    )
    return audio, meta


@router.post("/audio/bundle")
async def get_chunk_bundle(
    doc_id: str,
    body: BundleRequest,
    request: Request,
    e: str = Depends(valid_engine),
    v: str = Depends(valid_voice),
    s: float = Query(1.0),
) -> Response:
    """Many chunks in one response, for the phone's download: per chunk the
    `.opus` route's padded audio plus the `.json` route's meta, streamed in
    request order as each is ready (see `_bundle_frame`). A chunk not made
    yet comes back as `status: "pending"`, one the desktop gave up on as
    `"failed"` (the `.opus` route's 404 / 410). The per-request work (doc
    row, chunk list, pause table, readiness) is done once for the whole
    batch instead of twice per chunk, and file work runs off the loop."""
    db = request.app.state.db
    await fetch_doc_row(db, doc_id)
    try:
        chunks = await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        raise HTTPException(404, f"document {doc_id!r} has no chunks yet") from None
    by_id = {c["id"]: c for c in chunks}
    wanted = [(cid, by_id.get(cid)) for cid in body.chunk_ids]
    statuses = await asyncio.to_thread(
        lambda: {cid: audio_store.status(c, doc_id, e, v, s) for cid, c in wanted if c is not None}
    )
    pauses = await _tail_pauses(request, doc_id)
    any_ready = any(st == "ready" for st in statuses.values())
    silence = await audio_store.opus_silence() if any_ready else None

    async def frames():
        for cid, chunk in wanted:
            if chunk is None:
                yield _bundle_frame({"id": cid, "status": "failed", "error": "no such chunk"})
                continue
            if statuses.get(cid) == "ready":
                pad_ms = pauses.get(cid, chunk_pause.CHUNK_PAUSE_MS)
                try:
                    audio, meta = await asyncio.to_thread(_read_part, doc_id, e, v, s, cid, pad_ms, silence)
                    if audio is None:
                        path = await audio_store.ensure_padded(doc_id, e, v, s, cid, "opus", pad_ms)
                        audio = await asyncio.to_thread(path.read_bytes)
                        if (await asyncio.to_thread(_read_part, doc_id, e, v, s, cid, pad_ms, None))[1] != meta:
                            raise FileNotFoundError(path)  # another voice's by now: asked for again
                except (OSError, ValueError):
                    # Gone since the readiness check (pruned, re-synthesized).
                    yield _bundle_frame({"id": cid, "status": "pending"})
                    continue
                yield _bundle_frame({"id": cid, "status": "ready"}, audio, meta)
                continue
            r = await _not_ready_response(request, doc_id, cid, e, v, s)
            if r.status_code == 410:
                err = json.loads(bytes(r.body)).get("error")
                yield _bundle_frame({"id": cid, "status": "failed", "error": err})
            else:
                yield _bundle_frame({"id": cid, "status": "pending"})

    return StreamingResponse(frames(), media_type=BUNDLE_MEDIA_TYPE, headers={"Cache-Control": "no-store"})


class PriorityRequest(BaseModel):
    chunk_ids: list[str]
    # The phone's download manager, for a book it already queued: accepted
    # and ignored (the queue order covers it). Old clients omit it.
    background: bool = False


@router.post("/synthesis/priority", status_code=202)
async def set_priority(doc_id: str, body: PriorityRequest, request: Request) -> dict:
    # Invalidate requested chunks from the ready cache so they get re-synthesized
    # if their cached files were deleted (e.g., via prune or manual deletion)
    row = await fetch_doc_row(request.app.state.db, doc_id)
    for chunk_id in body.chunk_ids:
        request.app.state.scheduler.forget_chunk(doc_id, chunk_id)
    # A transiently-failed chunk the player is waiting on is re-armed now,
    # not whenever the dispatch loop next goes idle.
    if row["engine_id"] and row["voice_id"]:
        await request.app.state.scheduler.rearm_failed_for_priority(
            doc_id, body.chunk_ids, row["engine_id"], row["voice_id"]
        )
    request.app.state.scheduler.priority(doc_id, body.chunk_ids, background=body.background)
    return {"queued": len(body.chunk_ids)}


@router.post("/synthesis/all")
async def synthesize_whole_book(doc_id: str, request: Request) -> dict:
    """Asks for the WHOLE book to be synthesized in the background (the
    phone's "download while it is still busy"): appends the document to the
    generation queue (idempotent -- a book already queued keeps its place)
    unless every chunk already has audio.

    `added` says whether THIS call put the book in the queue (it was not
    there before). The phone remembers that and only undoes it (`DELETE`)
    for a book it queued itself -- one the desktop user queued stays."""
    db = request.app.state.db
    row = await fetch_doc_row(db, doc_id)
    if not row["engine_id"] or not row["voice_id"]:
        raise HTTPException(status_code=409, detail="This book has no voice selected yet.")
    # Rows that say `ready` for audio that is gone would make the book look
    # done (never queued) while the phone waits for those parts forever.
    try:
        chunks = await chunk_store.load_chunks(doc_id)
    except FileNotFoundError:
        chunks = []
    if chunks:
        stale = await audio_store.reset_missing_audio(db, chunks, doc_id, row["engine_id"], row["voice_id"])
        for chunk_id in stale:
            request.app.state.scheduler.forget_chunk(doc_id, chunk_id)
    summary = await audio_store.synthesis_summary(db, doc_id, row["engine_id"], row["voice_id"])
    remaining = summary["counts"]["pending"] + summary["counts"]["synthesizing"]
    added = False
    if remaining > 0:
        added = await generation.enqueue(request.app, doc_id)
        # Nobody has the book open on the computer: the engine must be
        # brought up here or the queue would wait for it forever.
        track_acquire(request, row["engine_id"])
        if added:
            # Only when the queue changed: the phone asks again for every
            # book it is still waiting on, and each publish rebuilds the
            # whole queue's state.
            await generation.refresh_and_publish(request.app)
    return {"queued": remaining > 0, "remaining": remaining, "added": added}


@router.delete("/synthesis/all")
async def stop_whole_book(doc_id: str, request: Request) -> dict:
    """Undoes `POST /synthesis/all`: takes the book out of the generation
    queue (the phone deleted its download, so nobody is waiting for the
    rest). Audio already made stays; a book not queued is a no-op."""
    await fetch_doc_row(request.app.state.db, doc_id)
    await generation.dequeue(request.app, doc_id)
    await generation.refresh_and_publish(request.app)
    return {"queued": False}


@router.post("/synthesis/pause")
async def pause_synthesis(doc_id: str, request: Request) -> dict:
    await fetch_doc_row(request.app.state.db, doc_id)
    request.app.state.scheduler.pause(doc_id)
    return {"paused": True}


@router.post("/synthesis/resume")
async def resume_synthesis(doc_id: str, request: Request) -> dict:
    await fetch_doc_row(request.app.state.db, doc_id)
    request.app.state.scheduler.resume(doc_id)
    return {"paused": False}
