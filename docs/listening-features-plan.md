# Listening features plan (2026-11-28)

The listening features Audible has that Kotoba still lacks. The user
decided to build all nine, later and in separate sessions. This file is
the handoff: each item says what it is, where it goes, and what to watch
out for, so any one item can be picked up on its own.

Items are ordered by size, smallest first. Items 1–6 are player work;
7–9 are library work. Items 1–3 and 5 are each about one session's work;
7–9 each need a schema change and api, web and phone work.

| # | Feature | Desktop | Phone | Api | Size |
|---|---|---|---|---|---|
| 1 | Auto-rewind on resume | yes | yes | no | S (done 2026-11-28) |
| 2 | Configurable skip intervals | yes | yes | settings only | S (done 2026-11-28) |
| 3 | Wider speed range, finer steps | yes | yes | validation only | S (done 2026-11-29) |
| 4 | Sleep timer on desktop | yes | (exists) | no | S–M (done 2026-11-29) |
| 5 | Shake to extend the sleep timer | no | yes | no | S (done 2026-11-29) |
| 6 | Bookmarks and notes | yes | yes | yes | L (done 2026-11-29) |
| 7 | Collections | yes | yes | yes | M–L (done 2026-11-29) |
| 8 | Group by author / series | yes | yes | yes + textpipe | M (done 2026-11-29) |
| 9 | Listening stats | yes | yes | yes | M–L (done 2026-11-29) |

## Ground truth (checked 2026-11-28)

- **Playback audio is always synthesized at 1.0x.** The web player
  requests `s=1.0` (`PLAYBACK_AUDIO_SPEED`, `apps/web/src/api/client.ts`)
  and applies speed client-side. Speed changes are therefore player-only,
  with no synthesis or cache impact.
- **Speed ranges:** the web is 0.8–3.0 in 0.1 steps
  (`apps/web/src/player/constants.ts`). The phone has fixed chips:
  0.75–2.5 in 0.25 steps (`speedSteps`,
  `apps/mobile/lib/player/player_controller.dart`). The api validates
  0.5–3.0 (`apps/api/app/models.py`, `DocumentSettingsUpdate.speed` and
  `default_speed`).
- **Skip controls:** the phone has fixed `replay_30`/`forward_30` buttons
  (`apps/mobile/lib/player/player_screen.dart`). The desktop moves by
  sentence (arrow keys) and has Media Session seek±, defaulting to 10s
  (`apps/web/src/player/mediaSession.ts`).
- **Sleep timer:** the phone has one in pure Dart
  (`apps/mobile/lib/player/logic/sleep_timer.dart`: off, a duration or end
  of chapter, with a linear fade). The desktop has none.
- **Positions** are `documents.position_sentence_id` +
  `position_offset_s` (`apps/api/app/schema.sql`). **Sentence ids are
  positional:** re-extract renumbers everything after a changed block (see
  the user guide, "Re-extract"). Anything that stores a sentence id
  (bookmarks, stats) has to survive that; see item 6.
- **Finished state** already exists (`documents.finished`, toggled from
  the library card menu, mirrored on the phone).
- **Metadata:** the EPUB parser reads `authors`
  (`packages/textpipe/textpipe/epub.py`, `metadata_values("creator")`).
  There is nothing yet for series, and PDFs have no author.
- **Phone playback** uses `just_audio` + `audio_service`. There is no
  sensors package yet (needed for item 5).
- **Schema changes** go through the api's existing migration mechanism in
  `apps/api/app/db.py` (`CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ADD
  COLUMN` guarded per version), the same way `queue_position` and
  `finished` were added.
- **Phone data path:** the phone talks to the desktop over the paired,
  pinned-TLS link (`apps/api/app/routers/phone.py`,
  `apps/mobile/lib/protocol/kotoba_api.dart`) and must work **offline**
  with downloaded books. Anything the phone writes (bookmarks, stats)
  needs the same queue-then-sync treatment as positions ("pending position
  syncs" in `apps/mobile/lib/state/app_state.dart`,
  `player/logic/sync_decision.dart`).

## 1. Auto-rewind on resume

**Status: done (2026-11-28).** Web `player/autoRewind.ts` + `playerActions.ts`,
phone `player/logic/auto_rewind.dart` + `player_controller.dart`, api
`settings.auto_rewind` (schema v22). Not yet tried end to end on a device.

When play resumes after a pause, jump back based on how long it was paused:

| Paused for | Rewind |
|---|---|
| < 10 s | 0 |
| 10 s – 5 min | 3 s |
| 5 min – 1 h | 10 s |
| > 1 h, or a new session | 20 s |

- One pure function in each app: `rewindFor(pausedMs) -> ms`, tested on
  its own. The web version lives next to `player/constants.ts`; the phone
  version goes in `player/logic/`.
- Only for a resume of the same book. Seeking or chapter skipping while
  paused cancels it (the user picked a spot).
- Never rewind past the start of the current chapter. On desktop, also
  snap to the start of a sentence: rewinding into the middle of a word
  sounds broken, and the sentence timings are already there.
- Setting: **Auto-rewind on/off** (default on), global. Store it in
  `settings` (api) so desktop and phone agree, and cache it on the phone.

## 2. Configurable skip intervals

**Status: done (2026-11-28).** Web `PlayerBar` skip buttons, `player/skipIntervals.ts`,
`skipByInterval` in `playerActions.ts`, J/L in `keyboardShortcuts.ts`, Media
Session defaults; phone `player/skip_icon.dart`, `player_screen.dart`,
`player_controller.dart` (notification/lock screen/Bluetooth go through its
`rewind()`/`forward()`); api `settings.skip_back_s`/`skip_forward_s` (schema
v23). Not yet tried end to end on a device.

- Two global settings: `skip_back_s` and `skip_forward_s`, each one of 10,
  15, 30, 45 or 60. Defaults: back 15, forward 30. Store them in the api
  `settings`; the phone reads them on sync and caches them.
- **Phone:** the buttons use the matching Material icon
  (`replay_10/30`, `forward_10/30`; for 15/45/60 draw the number over
  `replay`/`forward`). The notification and lock-screen actions in
  `audio_handler.dart` use the same values.
- **Desktop:** add visible skip back/forward buttons to `PlayerBar`
  (there are none now) and make the Media Session seek default use the
  setting. Keep ←/→ as *sentence* navigation and add `J`/`L` for time
  skip (as YouTube does); list both in `KeyboardShortcuts.tsx`.
- A skip that crosses a chunk boundary must be handled like a seek. Check
  that the web player's seek path handles a target in a chunk that isn't
  synthesized yet (it should show the buffering state, not throw).

## 3. Wider speed range, finer steps

- Target **0.5–3.5x in 0.05 steps**, same on both apps.
- Api: widen `ge=0.5, le=3.0` to `le=3.5` in both fields
  (`models.py`), and make the rounding contract 0.05 (see the comment at
  `models.py` near `default_speed`).
- Web: `SPEED_MIN=0.5`, `SPEED_MAX=3.5`, `SPEED_STEP=0.05`. ↑/↓ stay at
  0.1 per press (Shift for 0.05) so the keys still feel fast. The selector
  gets a slider plus preset chips (1.0, 1.25, 1.5, 2.0).
- Phone: replace the chip list with a slider (0.05 snap) + − / + buttons
  + the same presets.
- Check that pitch stays right at 3.5x: browsers keep pitch up to 4x;
  `just_audio` on Android uses ExoPlayer's Sonic. Listen to a sample at
  3.5x on both before calling this done.
- Exports stay at 1.0x (see the user guide), so this doesn't affect them.

**Status: done (2026-11-29).** Api: `le=3.5` on both speed fields, writes
rounded to 0.05 (`round(x * 20) / 20` in `routers/documents.py` and
`routers/settings.py`; the audio cache key stays the 1.0 base-speed one).
Web: `player/constants.ts` (range, `SPEED_KEY_STEP` 0.1, `SPEED_PRESETS`,
`clampSpeed` to 0.05, `formatSpeedValue`), new `components/SpeedControl.tsx`
(button + popover with slider, −/+, chips) replacing the `<select>` in
`PlayerBar`; Shift+↑/↓ steps 0.05; Connect `speed` command, the phone-remote
select in `NowPlayingBar`, the shortcut list and the settings default-speed
select all use the new range. Phone: `player/logic/speed.dart`, speed sheet
with slider (60 divisions), −/+ and presets (`speedSteps` list removed),
Connect remote buttons (0.1 per tap, 0.5-3.5) and the command executor
accept the new range. **Not yet done: pitch at 3.5x was NOT listened to**
on either the browser or the phone (ExoPlayer/Sonic); needs a device check.

## 4. Sleep timer on desktop

**Status: done (2026-11-29).** Web `player/sleepTimer.ts` (pure state
machine, tested), `player/sleepPosition.ts` (position and chapter end from
the chunk durations), `components/SleepTimerControl.tsx` (moon button +
popover in `PlayerBar`, 250 ms tick while active, `endListeningSession()` on
expiry) and `PlayerApi.setFadeGain` (multiplies the user's volume on the
`<audio>` element via the engine, never stored, so `setFadeGain(1)` restores
it exactly). Interaction that extends a nearly-expired duration timer is any
`keydown` or `pointerdown` anywhere in the window. End of chapter re-targets
the chapter being played if you jump elsewhere. Tests:
`SleepTimerControl.test.tsx` (button/popover; fade -> pause -> volume restore
with fake timers). Not tried in a real browser session.

- Port the phone's state machine (`sleep_timer.dart`) to TypeScript
  (`apps/web/src/player/sleepTimer.ts`), with the same modes (off, a
  duration, end of chapter) and the same fade. Port its tests too, so the
  two can't drift apart.
- Durations: 5, 10, 15, 30, 45, 60, 90 min, end of chapter.
- UI: a moon button in `PlayerBar` with a popover; while active it shows
  the remaining time ("12:04" or "End of ch.").
- Fade by ramping the player's gain (the web player's gain node or
  `audio.volume`, whichever the player owns), then pause and restore the
  volume.
- Any user interaction with playback (play, seek, key) during the last
  minute extends the timer by its original duration. This is the desktop
  equivalent of item 5.
- The timer doesn't survive a window close (nothing does; the app stops).

## 5. Shake to extend the sleep timer (phone)

**Status: done (2026-11-29), but the screen-off behaviour is NOT yet
checked on a device.** Whether accelerometer events still arrive with the
screen off while the `audio_service` foreground service runs has not been
tested (emulator or phone); until it is, treat shake-to-extend as
screen-on only. Done: `ShakeDetector` now needs jolts at least
`minJoltGapMs` (150 ms) apart (one swing sampled at ~100 Hz was counted as two
jolts), `sensors_plus` in `pubspec.yaml`, `PlayerController`
(`accelerometer` stream injected, subscribed only while a sleep timer runs and
the setting is on; `extendSleepByShake`: duration timers restart at their
original length via the new `SleepTimerState.duration`, end of chapter moves to
the end of the next chapter, fade undone, `HapticFeedback.mediumImpact`),
a "Sleep timer extended" snackbar in `PlayerScreen`, and the **Shake to
extend** switch (default on, local prefs `shake_to_extend`, never synced) in
Settings > Listening. Tests: `shake_detector_test.dart`,
`shake_extend_test.dart`. No manifest changes were needed.

- Add `sensors_plus`. Listen to the accelerometer **only while a sleep
  timer is active**, to save battery.
- Detection is a pure function over samples: magnitude minus gravity
  above about 2.5 g, at least twice within 600 ms. Test it with recorded
  sample sequences.
- On a shake, reset the timer to its original duration (end of chapter:
  extend to the end of the next chapter), undo the fade, and give haptic
  feedback plus a short toast.
- Setting: **Shake to extend** on/off (default on), phone-only.
- Check on a real device, with the screen off, whether accelerometer
  events still arrive while the `audio_service` foreground service runs.
  If they don't, document it as screen-on only.

## 6. Bookmarks and notes

**Status: done (2026-11-29).** Api `bookmarks` table (schema v24, plus a
`lost` column for "can't find this passage"), `routers/bookmarks.py`
(`GET/POST /api/docs/{id}/bookmarks`, `PATCH/DELETE /api/bookmarks/{id}`,
`GET /api/bookmarks?updated_since=` for the phone, `bookmark_count` on the
document, SSE `bookmarks.changed`), `services/bookmarks.py` (anchoring and
`reanchor`, called from `services/extraction.py` after a re-extract;
`tests/test_bookmarks.py`). Web `store/bookmarks.ts`, `lib/bookmarks.ts`,
`player/bookmarkActions.ts`, `components/BookmarkButton.tsx` (player bar),
`BookmarksMenu.tsx` (top bar panel + Markdown export), `BookmarksHost.tsx`
(loading, note dialog), `SentenceContextMenu.tsx` + margin markers in
`TextView.tsx`, `B` in `keyboardShortcuts.ts` (the sidebar toggle moved to
`Shift+B`). Phone `protocol/bookmark.dart`, `state/bookmark_repository.dart`
(offline queue + sync, shaped like `PositionSyncer`), `storage/bookmark_store.dart`,
`player/logic/bookmark_sync.dart` and `bookmark_anchor.dart`,
`player/bookmark_button.dart` (player chip), `screens/bookmarks_section.dart`
(book screen list), `widgets/bookmark_note_sheet.dart`; the desktop's phone
proxy allowlist (`apps/desktop/src/phone/server.js`) gained the three
bookmark routes. Not yet tried end to end on a device. Known limits: a
re-extract only fuzzy-matches single-sentence bookmarks (a range whose text
changed is marked lost); phone and desktop clocks are compared for
last-write-wins; phone-made bookmarks have no quote until synced when the
phone has no book text.

The big one. Audible calls these "clips". Our advantage is that we have
the text, so a bookmark shows the sentence and not only a timestamp.

**Data** (new table, api):

```sql
CREATE TABLE IF NOT EXISTS bookmarks (
    id TEXT PRIMARY KEY,              -- uuid, created on the client (phone offline)
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    sentence_id TEXT NOT NULL,        -- positional, see "re-anchoring"
    offset_s REAL NOT NULL DEFAULT 0,
    end_sentence_id TEXT,             -- optional range ("clip"); NULL = a point
    quote TEXT NOT NULL,              -- the sentence text(s) at creation time
    context_hash TEXT NOT NULL,       -- hash of quote + neighbouring sentence
    chapter_title TEXT,
    note TEXT,                        -- user's note, may be empty
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT                   -- soft delete, so phone sync can see deletes
);
```

**Re-anchoring after re-extract** is the hard part. Sentence ids are
positional, so after a re-extract each bookmark is re-resolved: first try
the same id if its text still equals `quote`, then search the new text for
`quote` (nearest match to the old position, using the neighbours to break
ties), then fall back to fuzzy matching. If nothing matches, keep the
bookmark and mark it "can't find this passage" rather than dropping it. Do
this in the re-extract path next to where the reading position is kept or
cleared (`POST /api/docs/{id}/reextract`), and test it with a doc whose
earlier blocks change.

**Api:** `GET/POST /api/docs/{id}/bookmarks`, `PATCH/DELETE
/api/bookmarks/{id}`, plus an `updated_since` query for phone sync. Add a
`bookmark_count` to the document listing.

**Desktop UI:**
- Add a bookmark from a button in `PlayerBar` and the `B` key (it
  bookmarks the current sentence). Right-clicking a sentence in `TextView`
  gives "Bookmark" / "Bookmark with note…". Selecting several sentences
  and bookmarking them makes a range.
- Bookmarked sentences get a subtle margin marker in `TextView`, which
  opens the note.
- A **Bookmarks** panel per book (next to the chapter list in the reader)
  lists the quote, note, chapter and time. Clicking an entry jumps to it,
  and each entry can be edited or deleted.
- Export the notes as Markdown (quotes + notes + chapters) from the
  panel: a cheap feature that people like.

**Phone UI:**
- A bookmark button on the player screen saves immediately, with an
  optional note sheet after. There's a list on the book screen; tapping an
  entry seeks there.
- **Offline-first:** create bookmarks locally with the uuid, queue them,
  and sync when connected (last write wins on `updated_at`; deletes are
  soft so they sync). Reuse the shape of the pending-position-sync code.

**Out of scope for now:** extracting audio clips (Audible's 30s clip
share), highlight colours, and sharing.

## 7. Collections

**Status: done (2026-11-29).** Api schema v26 (`collections`,
`collection_items`; `db.py`, `schema.sql`), `routers/collections.py`
(`GET/POST /api/collections`, `PATCH/DELETE /{id}`, `PUT /order`,
`PUT/DELETE /{id}/items/{doc}`, `PUT /{id}/items` to reorder; SSE
`collections.changed`), `Document.collection_ids` in the listing
(`routers/documents.py`) (`tests/test_collections.py`). Web
`lib/collections.ts` (smart shelves + filter), `store/collections.ts`,
`CollectionChips.tsx`, `CollectionsDialog.tsx`, `AddToCollectionDialog.tsx`,
wired in `LibraryTab.tsx` and the card menu in `Library.tsx`. The library had
no status filter (only search), so the smart shelves are new and compose with
the item 8 sort/group. Phone `DocSummary.collectionIds`, `PhoneCollection`,
`inShelf`/`filterShelf` in `logic/library_view.dart`, `_ShelfChips` in
`library_screen.dart` (`test/collections_test.dart`). New phone proxy route
`GET /api/collections` only (`apps/desktop/src/phone/server.js`). Read-only
on the phone.

- Tables: `collections (id, name, sort_order, created_at)` and
  `collection_items (collection_id, document_id, sort_order, added_at)`,
  primary key `(collection_id, document_id)`, cascade on delete of either
  side. A book can be in any number of collections.
- Api: CRUD for collections, add/remove/reorder items. Include
  `collection_ids` on each document in the listing so the UI can filter
  without extra calls.
- Desktop: a "Collections" filter row (chips) above the library grid, an
  "Add to collection…" entry in the library card's hamburger menu, and a
  manage dialog (rename, reorder, delete). Deleting a collection never
  deletes books.
- Built-in smart shelves, which are not stored: **In progress**,
  **Finished**, **Not started**. Derive them from
  `reading_progress`/`finished`. Check what the existing filter already
  covers first, so we don't duplicate it.
- Phone: the same chips on the library screen, read-only at first
  (manage on desktop). Editing on the phone can come later and would need
  offline sync like bookmarks.
- Trash: a trashed book disappears from collections and comes back into
  them on restore. Keep the rows; filter on `deleted_at`.

## 8. Group by author / series

**Status: done (2026-11-29).** textpipe `metadata.py` (`read_metadata`:
EPUB creators, `calibre:series`/`series_index`, EPUB3
`belongs-to-collection` + `group-position`; PDF info `/Author`),
`epub_reader.meta_elements`, series also in the EPUB `RawDocument.metadata`
(`tests/test_metadata.py`). Api schema v25 (`documents.author/series/
series_index`, `title_override/author_override/series_override/
series_index_override`, `metadata_version`), `services/book_details.py`
(effective values, `store_detected` after each extraction, startup
`backfill` from the stored source file, `apply_details`),
`PATCH /api/docs/{id}/details`, `resolve_title` honours `title_override`
(`tests/test_book_details.py`). Web `lib/libraryGrouping.ts`,
`components/EditDetailsDialog.tsx`, the sort/group select in
`LibraryTab.tsx`, section headers and "Book N of ..." in `Library.tsx`.
Phone `DocSummary.author/series/seriesIndex`, `LibrarySort.author/series`
+ `groupDocs` in `logic/library_view.dart`, `showSeries` on `DocCard`
(`test/author_series_test.dart`). No new phone proxy route: the fields ride
on `GET /api/docs`. Editing details is desktop only.

- **Extraction:** add `authors` (already parsed) and `series` +
  `series_index` to the document metadata. For EPUB, read
  `calibre:series` / `calibre:series_index` `<meta>` and EPUB3
  `belongs-to-collection` + `group-position`. For PDF, use the info dict
  `/Author` if present, otherwise nothing.
- New columns on `documents`: `author`, `series`, `series_index`, plus
  `*_override` columns the user can edit, so a re-extract never overwrites
  a manual fix. New extractions fill them in. For existing books, a
  one-off backfill re-reads only the metadata from the stored source file
  (no full re-extract).
- Library sort/group options: by author, then series, then series index.
  Grouped view shows section headers; series show "Book 2 of …". Books
  without metadata go under "Unknown author".
- An **Edit details** dialog (title, author, series, index) is reached
  from the card menu.
- KOReader sidecar and library-folder sync must not break: the metadata
  columns are independent of `library_book_id`.
- The phone gets the same fields in the listing and the same sort/group
  options.

## 9. Listening stats

**Status: done (2026-11-29).** Api schema v27 (`listening_sessions` table,
`documents.finished_at`; existing finished books are dated from their last
activity), `routers/stats.py` (`POST /api/stats/sessions` upsert by uuid, a
stale repost with an earlier `ended_at` is ignored; `GET /api/stats?from&to&tz_offset`;
`DELETE /api/stats` = Clear listening history, also clears `finished_at`),
`services/stats.py`, `finished_at` set/cleared in
`PATCH /api/docs/{id}/settings` when `finished` flips and set by a session
with `reached_end` (`tests/test_stats.py`, `test_db_migration.py`). Web
`player/listeningSessions.ts` (pure tracker) + `player/hooks/useListeningSessions.ts`
(one line in `PlayerContext.tsx`), `lib/stats.ts`, `components/StatsTab.tsx`,
`stats.css`, the Stats nav item in `App.tsx`. Phone
`player/logic/listening_session.dart` (tracker, summary), `protocol/listening_session.dart`,
`storage/listening_store.dart`, `state/listening_repository.dart` (offline
queue + sync, shaped like the bookmark repository), `player/listening_watcher.dart`
(observes `PlayerHost`, so `player_controller.dart` is untouched), the
Settings > Listening tile (`ListeningStatsTile`). The desktop's phone proxy
allowlist gained `POST /api/stats/sessions`. Not yet tried end to end on a
device.

Decisions:
- **Stats is a sidebar page** (under Other, next to Trash; not remembered as
  the stored library page), not a Settings section: it is a page to read, with
  a chart and a list, not a setting.
- Periods are "last 7 days" and "last 30 days" (inclusive of today), not
  calendar weeks/months. Days are the viewer's local days (`tz_offset`); a
  session belongs to the day it started on. "Finished this year" is the
  calendar year of today.
- Streak: consecutive days with at least 60 s of listening, ending today (or
  yesterday while today is still empty). Computed over the last year.
- "Reached the end" sets `finished_at` but not the `finished` flag (that
  stays an explicit toggle); flipping `finished` off clears `finished_at`.
- The phone's summary card only counts the sessions on that phone (kept 14
  days after they synced); the full cross-device view is the desktop's.
- Sleep timer hook: the desktop sleep timer (item 4, not here yet) should call
  `endListeningSession()` from `player/hooks/useListeningSessions.ts` when it
  fires; until then a sleep-timer pause ends the session 2 minutes later via
  the ordinary pause path. The phone's sleep timer already pauses through
  `pause()`, which the watcher sees.
- Out of scope: per-device breakdown in the UI (the `device` column is
  stored), the phone's full stats view, badges.

Original spec:

- Record *listening sessions*, not ticks:
  `listening_sessions (id, document_id, device ('desktop'|'phone:<pair id>'),
  started_at, ended_at, listened_s, start_sentence_id, end_sentence_id)`.
  `listened_s` is wall-clock playing time. Also store content time
  (`content_s`), so "1 h at 2x = 2 h of book" can be shown. A session
  ends on pause > 2 min, a book switch, the sleep timer, or app close.
  Flush every minute so a crash loses at most a minute.
- Phone: sessions are created offline and synced like bookmarks, keyed by
  uuid so a resync can't double-count.
- Api: `GET /api/stats?from&to` returns totals per day, per book, books
  finished (from `finished` + a new `finished_at` column, set when the
  toggle flips on or playback reaches the end) and current streak.
- Desktop: a **Stats** view, either a tab or in Settings; decide during the
  redesign. It shows this week and month, a bar chart per day, a
  per-book list, books finished this year, and the current streak.
  Follow the dataviz guidance and the redesign's colourless accent.
  Badges stay out (the user didn't want gamification beyond this), so ask
  before adding any.
- Phone: a small summary card (today / this week) on the library or
  settings screen, and the full view later.
- Privacy: this is local data like everything else. Add a **Clear
  listening history** button.

## Suggested order

1. Items 1 + 2 + 3 together: they touch the same files (player constants,
   `PlayerBar`, phone `player_screen`, `settings`), so do them as one pass.
2. Items 4 + 5: one sleep-timer pass.
3. Item 6, bookmarks. Do the api and re-anchoring first, then desktop,
   then phone with offline sync.
4. Item 8 before 7: the author/series metadata makes the library grouping
   UI make sense, and collections can reuse that UI.
5. Item 9 last. It reuses the offline-sync pattern from item 6.

Each step ends with the usual checks: unit tests for the pure logic, the
touched api/web/phone tests (short segments, see `CLAUDE.md`), and trying
it out in the real app on desktop and the emulator before calling it
done. Update `docs/user-guide.md` as each item lands.
