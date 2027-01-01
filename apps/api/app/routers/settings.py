"""`GET /api/settings`, `PUT /api/settings` — app-level defaults applied to
NEWLY uploaded documents (see `routers/documents.py::upload_document`).
Backed by the singleton `settings` table (id=1, seeded by the
SCHEMA_VERSION 4 migration / `schema.sql` for a fresh DB) — a single-user
app per the plan, so there's exactly one row, never a per-user table.

Validation mirrors `routers/documents.py::update_document_settings`
exactly (same engine/voice-existence checks against `EngineManager`'s
cached status, same speed range) — changing these defaults is the same
shape of write as changing one document's own settings, just against a
different table.

Several fields here AREN'T a per-document default but live, global
switches (`vram_reserve_mb`, `skip_credits`, `downloads_paused`, ...; see
their docstrings in `app/models.py`), applied immediately to
`app.state.engines`/`app.state.scheduler` on write, not just persisted for
future uploads. (`gpu_mode` is gone, ADR 35; an old client sending it is
ignored like any unknown field.)
"""

from __future__ import annotations

import json
from typing import Any

import aiosqlite
from fastapi import APIRouter, HTTPException, Request
from textpipe.language import normalize_language_tag

from app import config
from app.db import Database
from app.models import Settings, SettingsUpdate, VoiceRef
from app.services import audio_store, doc_language, generation, library_io, library_scan, library_sync
from app.services.events import GLOBAL_TOPIC
from app.json_body import StrictJSONRoute

router = APIRouter(route_class=StrictJSONRoute, prefix="/api/settings", tags=["settings"])


def _row_to_settings(row: aiosqlite.Row, learning: list[str]) -> Settings:
    return Settings(
        default_engine_id=row["default_engine_id"],
        default_voice_id=row["default_voice_id"],
        default_speed=row["default_speed"],
        default_skip_captions=bool(row["default_skip_captions"]),
        default_skip_footnotes=bool(row["default_skip_footnotes"]),
        default_skip_tables=bool(row["default_skip_tables"]),
        default_skip_front_matter=bool(row["default_skip_front_matter"]),
        default_skip_references=bool(row["default_skip_references"]),
        vram_reserve_mb=row["vram_reserve_mb"],
        library_folder_path=row["library_folder_path"],
        add_opened_files=bool(row["add_opened_files"]),
        skip_credits=bool(row["skip_credits"]),
        start_at_body=bool(row["start_at_body"]),
        auto_rewind=bool(row["auto_rewind"]),
        skip_back_s=row["skip_back_s"],
        skip_forward_s=row["skip_forward_s"],
        downloads_paused=bool(row["downloads_paused"]),
        parallel_prepare=row["parallel_prepare"],
        opus_bitrate_kbps=row["opus_bitrate_kbps"],
        preferred_voices=_load_preferred_voices(row["preferred_voices_json"]),
        favourite_voices=_load_favourite_voices(row["favourite_voices_json"]),
        keep_earlier_voices=bool(row["keep_earlier_voices"]),
        languages_read=json.loads(row["languages_read_json"]),
        languages_learning=learning,
        organize_library=bool(row["organize_library"]),
        collection_folders=bool(row["collection_folders"]),
        library_files=bool(row["library_files"]),
    )


def _load_favourite_voices(raw: str | None) -> list[VoiceRef]:
    try:
        return [VoiceRef.model_validate(v) for v in json.loads(raw or "[]")]
    except (ValueError, TypeError):
        return []


def _load_preferred_voices(raw: str | None) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def _validate_preferred_voices(
    engines_mgr, preferred: dict[str, dict[str, str]]
) -> dict[str, dict[str, str]]:
    """Normalizes language keys to their primary subtag and checks each
    voice exists on its engine and speaks that language (skipped for an
    engine that can't be asked right now, like the default-voice check)."""
    out: dict[str, dict[str, str]] = {}
    for engine_id, by_language in preferred.items():
        later = engine_id in config.card_later_engines()  # the page sends back what it got
        if engine_id not in engines_mgr.configs and not later:
            raise HTTPException(400, f"unknown engine {engine_id!r}")
        try:
            voices = {} if later else {v["id"]: v for v in await engines_mgr.voices(engine_id)}
        except KeyError:
            raise HTTPException(400, f"unknown engine {engine_id!r}") from None
        clean: dict[str, str] = {}
        for language, voice_id in by_language.items():
            key = doc_language.primary(language)
            if not key or not key.isalpha() or len(key) > 3:
                raise HTTPException(400, f"invalid language {language!r}")
            if voices:
                voice = voices.get(voice_id)
                if voice is None:
                    raise HTTPException(400, f"unknown voice {voice_id!r} for engine {engine_id!r}")
                if not doc_language.same_language(voice.get("language", "en-US"), key):
                    raise HTTPException(400, f"voice {voice_id!r} does not speak {key!r}")
            clean[key] = voice_id
        if clean:
            out[engine_id] = clean
    return out


async def _fetch_row(db: Database) -> aiosqlite.Row:
    cur = await db.execute("SELECT * FROM settings WHERE id = 1")
    row = await cur.fetchone()
    if row is None:
        # Defensive only -- the migration/schema.sql always seeds this row
        # for both fresh and upgraded DBs -- but a DB that somehow lost it
        # shouldn't 500 forever; reseed with the column defaults and retry.
        async with db.transaction() as tx:
            await tx.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
        cur = await db.execute("SELECT * FROM settings WHERE id = 1")
        row = await cur.one()
    return row


@router.get("", response_model=Settings)
async def get_settings(request: Request) -> Settings:
    db: Database = request.app.state.db
    row = await _fetch_row(db)
    return _row_to_settings(row, await doc_language.being_learned(db))


def _check_vram_reserve(gpu: dict[str, Any], reserve_mb: int) -> None:
    """Refuses (422) a reserve of at least the whole card (#232): with it
    nothing can ever be prepared, and the status banner can only blame other
    apps. Accepted as is when the card can't be read (no reading, CPU only)."""
    total = gpu.get("total_mb") if gpu.get("available") else None
    if total and reserve_mb >= total:
        raise HTTPException(
            422,
            f"This graphics card has {total / 1024:.1f} GB of video memory. "
            "Keep free less than that, or nothing can be prepared.",
        )


@router.put("", response_model=Settings)
async def update_settings(update: SettingsUpdate, request: Request) -> Settings:
    db: Database = request.app.state.db
    engines_mgr = request.app.state.engines
    row = await _fetch_row(db)

    target_engine_id = (
        update.default_engine_id if update.default_engine_id is not None else row["default_engine_id"]
    )

    if update.vram_reserve_mb is not None:
        _check_vram_reserve(engines_mgr.vram_status(), update.vram_reserve_mb)

    if update.default_engine_id is not None and update.default_engine_id not in engines_mgr.configs:
        raise HTTPException(400, config.unknown_engine(update.default_engine_id))

    if update.default_voice_id is not None:
        if not target_engine_id:
            raise HTTPException(400, "cannot set default_voice_id without a default_engine_id")
        try:
            voices = await engines_mgr.voices(target_engine_id)
        except KeyError:
            raise HTTPException(400, config.unknown_engine(target_engine_id)) from None
        # An unreachable engine reports an empty voice list (see
        # `EngineManager._fetch_status`) -- same permissive fallback
        # `update_document_settings` uses, since we can't validate a voice
        # id against an engine we can't currently ask.
        if voices and not any(v["id"] == update.default_voice_id for v in voices):
            raise HTTPException(
                400, f"unknown voice {update.default_voice_id!r} for engine {target_engine_id!r}"
            )

    fields: dict[str, object] = {}
    for name in (
        "default_engine_id",
        "default_voice_id",
        "default_skip_captions",
        "default_skip_footnotes",
        "default_skip_tables",
        "default_skip_front_matter",
        "default_skip_references",
        "vram_reserve_mb",
        "add_opened_files",
        "skip_credits",
        "start_at_body",
        "auto_rewind",
        "skip_back_s",
        "skip_forward_s",
        "downloads_paused",
        "opus_bitrate_kbps",
        "keep_earlier_voices",
        "organize_library",
        "collection_folders",
        "library_files",
    ):
        value = getattr(update, name)
        if value is not None:
            fields[name] = int(value) if isinstance(value, bool) else value
    if update.default_speed is not None:
        # Range (0.5-3.5) validated by SettingsUpdate's Field constraint
        # (422 outside it); quantized to 0.05 here -- same rounding
        # `update_document_settings` applies to a document's own speed.
        fields["default_speed"] = round(update.default_speed * 20) / 20

    if update.organize_library is False:
        # Turned on again later, the user sees the changes first again.
        fields["tidied_folder"] = None
    if update.collection_folders is False:
        fields["collection_folders_in"] = None

    if update.preferred_voices is not None:
        fields["preferred_voices_json"] = json.dumps(
            await _validate_preferred_voices(engines_mgr, update.preferred_voices)
        )

    if update.languages_read is not None:
        tags = [doc_language.primary(normalize_language_tag(c)) for c in update.languages_read]
        if not all(tags):
            raise HTTPException(400, "languages_read: unknown language")
        fields["languages_read_json"] = json.dumps(list(dict.fromkeys(tags)))

    if update.favourite_voices is not None:
        # Not checked against the installed voices: a favourite outlives
        # its voice or model being removed. Duplicates are dropped.
        unique = {(f.engine_id, f.voice_id): f.model_dump() for f in update.favourite_voices}
        fields["favourite_voices_json"] = json.dumps(list(unique.values()))

    if "parallel_prepare" in update.model_fields_set:
        # null clears the limit (automatic); a number sets it.
        fields["parallel_prepare"] = update.parallel_prepare

    if update.library_folder_path is not None:
        # Unlike every other field above, `None` isn't "leave unchanged"
        # for THIS field the way it is for the rest of SettingsUpdate --
        # see SettingsUpdate.library_folder_path's docstring: `""` clears
        # it to NULL, any other non-empty string is validated (rejected at
        # save time with a clear message, not silently stored) before being
        # written verbatim.
        if update.library_folder_path == "":
            fields["library_folder_path"] = None
        else:
            try:
                await library_io.run(
                    update.library_folder_path,
                    library_scan.resolve_library_path,
                    update.library_folder_path,
                    config.get_host_home_dir(),
                )
            except library_scan.LibraryUnreachable as exc:
                raise HTTPException(503, exc.detail) from None
            except library_scan.LibraryScanError as exc:
                raise HTTPException(400, exc.detail) from None
            fields["library_folder_path"] = update.library_folder_path

    if fields:
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        async with db.transaction() as tx:
            await tx.execute(f"UPDATE settings SET {set_clause} WHERE id = 1", tuple(fields.values()))

    # `skip_credits` is global too: refresh the scheduler's cached copy and
    # wake every loop so skipped/unskipped credit chunks are re-ranked now.
    if update.skip_credits is not None:
        request.app.state.scheduler.set_skip_credits(update.skip_credits)

    # `vram_reserve_mb` is likewise live (see its docstring in
    # app/models.py) -- the next governor tick (<=3s) picks up the new
    # budget on its own, but applying it here means a test (or a user
    # narrowing the reserve to force pressure) doesn't have to wait one out.
    if update.vram_reserve_mb is not None:
        engines_mgr.set_vram_reserve_mb(update.vram_reserve_mb)

    # Every Document's effective start changes: the scheduler re-ranks from
    # the new start and clients refetch their documents (the event below).
    if update.start_at_body is not None:
        request.app.state.scheduler.set_start_at_body(update.start_at_body)

    # `downloads_paused` is a live switch: the scheduler's
    # cached copy flips and every loop wakes now; the queue panel hears it
    # through the same `generation.queue` event the dedicated endpoint sends.
    if update.downloads_paused is not None:
        request.app.state.scheduler.set_downloads_paused(update.downloads_paused)
        await generation.refresh_and_publish(request.app)

    # The engine pool's limit is live: the scaler re-reads it on its next
    # tick; nudge it so the change shows up within a moment.
    if "parallel_prepare" in update.model_fields_set:
        scaler = getattr(request.app.state, "scaler", None)
        if scaler is not None:
            scaler.wake()

    # New audio is encoded at the new bitrate from now on.
    if update.opus_bitrate_kbps is not None:
        audio_store.set_opus_bitrate_kbps(update.opus_bitrate_kbps)

    if update.organize_library or update.collection_folders:
        library_sync.tidy_soon(request.app)
    if update.library_files is not None or update.library_folder_path is not None:
        request.app.state.library_files.wake()

    # Every write is announced, so another window (or tab) shows it without
    # a reload (#205). `start_at_body` also moves every document's start,
    # so that reason tells clients to refetch their documents too.
    if fields:
        reason = "start_at_body" if update.start_at_body is not None else "settings"
        await request.app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": reason})

    row = await _fetch_row(db)
    return _row_to_settings(row, await doc_language.being_learned(db))
