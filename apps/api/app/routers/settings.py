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

`gpu_mode` and `vram_reserve_mb` are the two fields here that AREN'T a
per-document default: both are live, global switches (see `GpuMode` and
`Settings.vram_reserve_mb`'s docstrings in `app/models.py`) applied
immediately to `app.state.engines`/`app.state.scheduler` on write, not
just persisted for future uploads.
"""

from __future__ import annotations

import aiosqlite
from fastapi import APIRouter, HTTPException, Request

from app import config
from app.models import Settings, SettingsUpdate, normalize_gpu_mode
from app.services import generation, library_scan
from app.services.events import GLOBAL_TOPIC

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _row_to_settings(row: aiosqlite.Row) -> Settings:
    return Settings(
        default_engine_id=row["default_engine_id"],
        default_voice_id=row["default_voice_id"],
        default_speed=row["default_speed"],
        default_skip_captions=bool(row["default_skip_captions"]),
        default_skip_footnotes=bool(row["default_skip_footnotes"]),
        default_skip_tables=bool(row["default_skip_tables"]),
        default_skip_front_matter=bool(row["default_skip_front_matter"]),
        gpu_mode=normalize_gpu_mode(row["gpu_mode"]),
        vram_reserve_mb=row["vram_reserve_mb"],
        library_folder_path=row["library_folder_path"],
        default_ephemeral=bool(row["default_ephemeral"]),
        skip_credits=bool(row["skip_credits"]),
        keep_synthesized_audio=bool(row["keep_synthesized_audio"]),
        audio_retention_days=row["audio_retention_days"],
        start_at_body=bool(row["start_at_body"]),
        auto_rewind=bool(row["auto_rewind"]),
        skip_back_s=row["skip_back_s"],
        skip_forward_s=row["skip_forward_s"],
        downloads_paused=bool(row["downloads_paused"]),
        parallel_prepare=row["parallel_prepare"],
    )


async def _fetch_row(db: aiosqlite.Connection) -> aiosqlite.Row:
    cur = await db.execute("SELECT * FROM settings WHERE id = 1")
    row = await cur.fetchone()
    if row is None:
        # Defensive only -- the migration/schema.sql always seeds this row
        # for both fresh and upgraded DBs -- but a DB that somehow lost it
        # shouldn't 500 forever; reseed with the column defaults and retry.
        await db.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
        await db.commit()
        cur = await db.execute("SELECT * FROM settings WHERE id = 1")
        row = await cur.fetchone()
    return row


@router.get("", response_model=Settings)
async def get_settings(request: Request) -> Settings:
    db: aiosqlite.Connection = request.app.state.db
    row = await _fetch_row(db)
    return _row_to_settings(row)


@router.put("", response_model=Settings)
async def update_settings(update: SettingsUpdate, request: Request) -> Settings:
    db: aiosqlite.Connection = request.app.state.db
    engines_mgr = request.app.state.engines
    row = await _fetch_row(db)

    target_engine_id = (
        update.default_engine_id if update.default_engine_id is not None else row["default_engine_id"]
    )

    if update.default_engine_id is not None and update.default_engine_id not in engines_mgr.configs:
        raise HTTPException(400, f"unknown engine {update.default_engine_id!r}")

    if update.default_voice_id is not None:
        if not target_engine_id:
            raise HTTPException(400, "cannot set default_voice_id without a default_engine_id")
        try:
            voices = await engines_mgr.voices(target_engine_id)
        except KeyError:
            raise HTTPException(400, f"unknown engine {target_engine_id!r}") from None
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
        "gpu_mode",
        "vram_reserve_mb",
        "default_ephemeral",
        "skip_credits",
        "keep_synthesized_audio",
        "audio_retention_days",
        "start_at_body",
        "auto_rewind",
        "skip_back_s",
        "skip_forward_s",
        "downloads_paused",
    ):
        value = getattr(update, name)
        if value is not None:
            fields[name] = int(value) if isinstance(value, bool) else value
    if update.default_speed is not None:
        # Range (0.5-3.5) validated by SettingsUpdate's Field constraint
        # (422 outside it); quantized to 0.05 here -- same rounding
        # `update_document_settings` applies to a document's own speed.
        fields["default_speed"] = round(update.default_speed * 20) / 20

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
                library_scan.resolve_library_path(update.library_folder_path, config.get_host_home_dir())
            except library_scan.LibraryScanError as exc:
                raise HTTPException(400, exc.detail) from None
            fields["library_folder_path"] = update.library_folder_path

    if fields:
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        await db.execute(f"UPDATE settings SET {set_clause} WHERE id = 1", tuple(fields.values()))
        await db.commit()

    # `gpu_mode` is a live switch, not a per-document default (see
    # `Settings.gpu_mode`'s docstring in app/models.py) -- apply it to the
    # running system immediately rather than waiting for the next document
    # to touch the scheduler. `set_gpu_mode` itself unloads every loaded
    # engine right away for "paused"; `wake_all_engines` covers "balanced"
    # (retarget to the buffered forward-fill) and "full" (resume unbounded
    # prefetch) without waiting out `IDLE_POLL_S`.
    if update.gpu_mode is not None:
        await engines_mgr.set_gpu_mode(update.gpu_mode)
        request.app.state.scheduler.wake_all_engines()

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

    # Retention changes shift every Downloads row's expiry: tell clients.
    if update.keep_synthesized_audio is not None or update.audio_retention_days is not None:
        await request.app.state.bus.publish(GLOBAL_TOPIC, "storage.changed", {"reason": "settings"})

    # Every Document's effective start changes: the scheduler re-ranks from
    # the new start and clients refetch their documents.
    if update.start_at_body is not None:
        request.app.state.scheduler.set_start_at_body(update.start_at_body)
        await request.app.state.bus.publish(GLOBAL_TOPIC, "settings.changed", {"reason": "start_at_body"})

    # `downloads_paused` is a live switch like `gpu_mode`: the scheduler's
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

    row = await _fetch_row(db)
    return _row_to_settings(row)
