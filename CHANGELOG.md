# Changelog

Notable changes, kept by hand. Newest entry first.

## 2026-09-29 — dev: tests run on the laptop; arch-server is opt-in

With the Electron desktop app running the stack locally, forcing every
test run onto `arch-server` stopped making sense.

- Removed `scripts/on-server.sh` (the `just test`/`contract`/`e2e`
  redirect to `just remote`) and the `claude-guard.sh` `PreToolUse` hook
  plus `.claude/settings.json`.
- CLAUDE.md "Running things": run tests locally in short segments (one
  file or `-k` test, a sentence or two for synthesis), not the full suite.
- `just remote`, `just deploy` and `just server-down` stay, used only on
  purpose. ADR 21 marked superseded.

## 2026-09-28 — api: synthesize at 1.0x only; stop re-encoding for playback speed

Playback speed has been the browser's `playbackRate` since M10.3, and the
player only ever fetches 1.0x audio. The scheduler never caught up: it
still queued work at each document's `speed`, so a book set to 1.5x got
its 1.0x audio made **and** an ffmpeg `atempo` re-encode of every chunk
that nothing played. That meant one extra ffmpeg run per chunk and double
the disk space for any book not at 1.0x. See ADR 24.

- `apps/api/app/services/scheduler.py` — jobs are keyed on
  `audio_store.BASE_SPEED`, never `doc["speed"]`. The `speed != 1.0`
  branch of `_run_job` and `_ensure_base_speed` are gone.
- `apps/api/app/routers/documents.py` — `GET /docs/{id}/chunks` reports
  readiness at 1.0x. It used the document's speed, so a 1.5x book showed
  chunks as not ready while their 1.0x audio sat on disk.
- `apps/api/app/services/audio_store.py` — `derive_speed_variant`,
  `apply_atempo_opus` and `_atempo_factors` deleted. `status()` keeps its
  `derived_from` check for non-1.0 files already on disk.
- Tests: the derivation tests are removed; new ones check that a 3.0x
  document is synthesized and stored at 1.0x only, and that `/chunks`
  readiness uses 1.0x.
- Docs: ADR 24 added, ADR 8 marked superseded, the Structurizr model and
  `06-data.md` updated, stale comments in `export.py`, `routers/audio.py`
  and `scripts/prune.sh` corrected.

**Not done:** old non-1.0 speed directories stay on disk, and `just prune`
keeps any that `chunk_audio` lists as ready, so it will not free that
space yet.

Verified locally with `KOTOBA_FORCE_LOCAL=1`, one file at a time:
audio_store 7, scheduler 67, export 13, audio_router 15, prune 4,
generation 19, and the two affected documents tests, all passing. The
full suite has not been run on the server — it was suspended at the time.

## 2026-09-28 — web: drop the mobile PWA; this is a desktop app

Kotoba targets computers. The offline phone app built as M7 was real and
worked, but it doubled the surface every playback, caching and position
change had to be reasoned about, for a target nobody was asking for.

Removal cost three small edits, which is the whole point of how M7 was
arranged: the dependency ran one way. `mobile/` imported 14 modules from
`src/`; `src/` knew it existed in exactly one guarded line.

- `apps/web/mobile/` — deleted, 39 files / 10,062 lines: the service
  worker and its pure routing table, the IndexedDB store, the download
  manager, the offline outbox, the mobile shell, the manifest and icons,
  and their tests.
- `apps/web/src/main.tsx` — the `VITE_MOBILE`-guarded dynamic import of
  `mobile/entry.ts` is gone; the file just mounts `<App />`.
- `apps/web/vite.config.ts` — drops the PWA asset-copy plugin and the
  whole `mode === "sw"` build branch. One build again, not two.
- `apps/web/package.json` — `typecheck:mobile` / `typecheck:sw` removed;
  `build` is back to `tsc --noEmit && vite build`.
- `apps/api/Dockerfile` — `ENV VITE_MOBILE=1` removed from the web-build
  stage.
- `apps/web/index.html`, `src/api/client.ts`, `src/api/client.test.ts` —
  comments that pointed at deleted files rewritten. `client.ts` also still
  described `player/timeStretch.ts`, itself deleted back in M10.3; fixed
  in the same sentence.

**Deliberately kept** — desktop features that only look mobile:
`player/MediaElementEngine.ts` and `GET .../audio/{chunk}.webm`
(MediaSource playback, M10) and `player/mediaSession.ts` (media keys,
headsets, MPRIS).

Verified: `npm run build` clean (69 modules; no `sw.js`, no
`manifest.webmanifest`, no `icons/` in `dist/`), and 533 tests across 38
files pass. The full suite has not been run on the server — it was
suspended at the time.

Architecture model updated to match (`docs/architecture/`): three
containers, two component views and one dynamic view removed, ADR 16
marked superseded, ADR 23 added recording this.

## 2026-09-22 — player: OS media controls (headset play/pause) actually work

Playing a book never registered as playing audio with the OS, so a
Bluetooth headset's double-tap, the keyboard's media keys and
`playerctl`/MPRIS had nothing to control.

The player's Media Session integration existed but was anchored the wrong
way. A browser only grants a page an OS media session once a real
`<audio>`/`<video>` element is playing genuinely non-silent media;
`AudioEngine` schedules raw `AudioBufferSourceNode`s, which never counts.
The previous attempt routed the engine's master gain into a
`MediaStreamAudioDestinationNode` and played that stream through a hidden
element — but **Firefox registers no media session at all for a
MediaStream-backed element**, so it bought nothing while making the app's
only audible path a detour. Measured directly against Zen/Firefox on this
machine over MPRIS:

| hidden element plays | media session? |
| --- | --- |
| `srcObject` = engine's `MediaStream` (what shipped) | no |
| 60s of true digital silence | no |
| a real clip, digitally non-silent | **yes** |

- `apps/web/src/player/AudioEngine.ts` — master gain goes back to
  `ctx.destination`; `getMediaStream()` and the `MediaStreamAudio
  DestinationNode` are gone.
- `apps/web/src/player/mediaSession.ts` — owns a hidden looping "anchor"
  `<audio>` element playing a generated 15s WAV blob: a 20 Hz sine at
  ~-34 dBFS, inaudible in practice but far from silent digitally, which is
  what the browsers' audibility checks actually measure. Played and paused
  in lockstep with real playback — the OS reads playing-vs-paused off the
  element, not off `navigator.mediaSession.playbackState`, and the session
  survives the element being paused, which is what makes
  resume-from-headset work. `setStream()` is replaced by
  `createAnchorObjectUrl()`.
- `apps/web/src/player/PlayerContext.tsx` — drops the per-transition
  `setStream(engine.getMediaStream())` call.

Verified over MPRIS against the real module: play/pause/next/previous and
seek all reach the app, including a double-tap while paused. Known wart:
Firefox takes the track *length* from the element, so a now-playing
scrubber shows the anchor clip's 15s rather than the real position
(Chrome honors `setPositionState`). Display only; the transport controls
are correct.

## 2026-09-21 — library: hamburger menu + "mark as finished"

The library grid's per-card action row (always-visible generate/re-extract/
delete icon buttons) became a hamburger menu, with a new "mark as
finished" toggle added under it.

**Backend**
- `apps/api/app/schema.sql`, `app/db.py` — new `documents.finished` column
  (migration bump), independent of `reading_progress`/`position_sentence_id`
  so resuming playback later doesn't silently clear it.
- `app/models.py` — `Document.finished`, `DocumentSettingsUpdate.finished`.
- `app/routers/documents.py` — `finished` readable/writable via the
  existing `PATCH /api/docs/{id}/settings`.

**Frontend**
- `apps/web/src/api/types.ts` — `Document.finished`,
  `DocumentSettingsUpdate.finished`.
- `apps/web/src/components/icons.tsx` — new `IconMenu` (hamburger glyph).
- `apps/web/src/components/Library.tsx` — the old icon row is now a single
  hamburger button opening a dropdown: Generate/Stop in background,
  Re-extract text, **Mark as finished / unfinished** (new), Delete. Closes
  on outside click, Escape, or after picking an item.
  `ReadingProgressBar` shows a full "finished" bar whenever `doc.finished`
  is set, independent of the real reading-position fraction.
- `apps/web/src/styles.css` — `.library-item-menu`/`-menu-button`/
  `-menu-dropdown`/`-menu-item` replace the old `.library-item-actions`/
  `-generate`/`-reextract`/`-delete` rules; the menu sits as a sibling of
  `.library-item-cover-wrap` (not a child) so the dropdown isn't clipped
  by that element's `overflow: hidden`.
- Tests updated/added in `Library.test.tsx`, `App.test.tsx`,
  `store/reader.test.ts`.

Verified on `arch-server`: `tsc --noEmit` clean, 33 files / 429 frontend
tests passing.
