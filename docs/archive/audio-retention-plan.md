# Audio retention + Downloads tab — plan (2026-11-12)

> **Changed on 2026-12-20:** audio is no longer removed after some days
> without use. `keep_synthesized_audio`, `audio_retention_days`, the "last
> used" tracking and the cleanup of unused audio below are gone: audio stays
> until it is deleted. The export delivery rule always applies, and the
> storage endpoints no longer report the settings, `last_used_at` or
> `expires_at`.

User decision: synthesized audio should **not** pile up on this PC unless the
user says so. One global switch, auto-cleanup of unused audio after N days,
exports deleted from the PC once the phone has them, and a **Downloads** tab
(next to Documents | Library) listing the audio stored on this computer.

## Settings (global, `GET/PUT /api/settings`)

- `keep_synthesized_audio: bool` — default **false**. When true nothing is
  auto-deleted (neither chunk audio nor delivered exports).
- `audio_retention_days: int` — default **7**, range 1–365. Only used when
  `keep_synthesized_audio` is false.

## "Last used" tracking

Per document, `audio_last_used_at` (new nullable column on `documents`,
added via the api's existing schema/migration mechanism). Bumped (at most
once a minute per doc, to avoid write storms) when:
- any chunk audio of the doc is served (`/audio/{chunk}.opus|.webm|.json`),
- the scheduler synthesizes a chunk of the doc,
- an export of the doc runs.
Migration / first run: docs that already have audio on disk but a NULL
`audio_last_used_at` get it set to **now** (no surprise mass deletion).

## Cleanup task

Runs in the api lifespan every hour (and once ~1 min after startup), like the
trash purge. When `keep_synthesized_audio` is false, for each doc with
`audio_last_used_at` older than `audio_retention_days`:
- skip it if it is the playing doc, has an export job running, or is in the
  generation queue;
- delete its whole chunk-audio tree `data/docs/<doc>/audio/` and its
  `chunk_audio` rows, and tell the scheduler (`invalidate_doc`-style) so
  readiness/derived queue state is consistent;
- export files are NOT touched by this task (see delivery rule).
Emit an SSE event (`storage.changed`) after any deletion.

## Export delivery rule

New endpoint `POST /api/exports/{job_id}/delivered` (204): the phone calls
it after it has the export file + timeline saved locally. It records
`delivered_to_phone_at` on the export job (params/metadata column, whatever
fits the existing jobs table) and, when `keep_synthesized_audio` is false,
deletes the export file and its `.timeline.json` sidecar from the PC. The
export list item then shows `status: "delivered"` (or a `delivered_at`
field + `file_present: false` — keep the existing status enum stable if
the web/phone rely on it; document the choice). `GET .../download` for a
deleted delivered export returns 410 Gone.

**Implemented choice (api):** the status enum is unchanged. A delivered
export stays `status: "done"` (not `"missing"`) and the export list item
gains `delivered_at` (ISO|null) and `file_present` (bool); after removal
`file_present: false`, `download_url: null`, and `GET .../download` and
`.../timeline` return 410. `POST .../delivered` is idempotent, 404 for an
unknown job, 409 if the export isn't `done`. It emits `storage.changed`.

## Storage endpoints

- `GET /api/storage/audio` →
  ```json
  {"total_bytes": 123, "keep_synthesized_audio": false, "audio_retention_days": 7,
   "docs": [{"doc_id": "...", "title": "...", "total_bytes": 1, "audio_bytes": 1,
             "exports_bytes": 0, "last_used_at": "ISO|null",
             "expires_at": "ISO|null",
             "voices": [{"engine_id": "kokoro", "voice_id": "af_heart",
                         "chunks_ready": 120, "chunks_total": 5000, "bytes": 1}],
             "exports": [{"job_id": "...", "format": "m4b", "bytes": 1}]}]}
  ```
  Only docs with any bytes on disk; sorted by `total_bytes` desc. Sizes from
  the filesystem (`os.scandir` walk), computed off the event loop.
  `expires_at` = last_used_at + retention days when not keeping, else null.
- `DELETE /api/docs/{doc_id}/audio` → 204: delete chunk audio (all voices)
  now, same safety skips as the cleanup except it is allowed for the
  playing doc only if playback is stopped (else 409). Exports untouched.

## Desktop web: Downloads tab

Third tab in the sidebar segmented control: **Documents | Library |
Downloads**. Lists per book (user chose "per book audio + size"): title,
voice(s) with "N% synthesized", disk size (audio + exports), "Removed in
N days" (or "Kept" when the global switch is on), and a **Delete audio**
button (inline confirm, no window.confirm). Empty state: "No audio stored
on this computer." Live-updates on `storage.changed` / chunk events /
export events. Settings dialog gets the two settings (Storage category or
the closest existing one).

## Phone

After a successful download (file + timeline saved), call
`POST /api/exports/{job_id}/delivered` (best effort, retried on next
connect if it fails). The desktop phone proxy allowlist gets
`POST /api/exports/{id}/delivered`.
