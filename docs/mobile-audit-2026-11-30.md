# Phone app (apps/mobile) audit: improvements to make

Audit date: 2026-11-30, `redesign` branch, with uncommitted changes in the working tree.

At the time of the audit, `flutter analyze` was clean and all 466 tests passed. Design audit score: 12/20 (Accessibility 2, Theming 3, Android conformance 3, Adaptivity 2, UX & copy 2). Performance: 2/4. None of the 33 rendered screenshots showed a RenderFlex overflow.

Line numbers refer to the tree as it was on that date. Check them before editing.
Run the tests like this:
`export PATH="$HOME/aldea/.scratch/phone-e2e/flutter/bin:$PATH" PUB_CACHE="$HOME/aldea/.scratch/pub-cache"; cd apps/mobile && flutter test test/<file>`

Suggested order: section 1, then 2, 3, 4, 5, 6.

---

## 1. Bugs

- [x] **P2: Deleting a book while it downloads brings its files back.**
  - Where: `lib/state/download_manager.dart:292` (`deleteBook`), and in `lib/state/chunk_downloader.dart`: `dispose` (~218), `_fetchOne` (~549), `_saveExtras` (~589).
  - What happens: `dispose()` only sets `_stopped` and calls `_persist(force:true)` without waiting for it. A part that is still being fetched gets saved after `chunkStore.deleteBook`, which recreates the folder. `book.json` can come back too, so the book still plays offline from the leftovers, and they can't be deleted from the app.
  - Fix:
    - Add `Future<void> stop()`. It wakes the download loop, then waits for the loop, the in-flight parts and `_persisting` to finish. `deleteBook` must await it before deleting.
    - In `_fetchOne` and `_saveExtras`, check `_stopped` after every await, before writing anything.
    - Skip the forced persist when the book is being deleted.

- [x] **P2: Tapping a book in the Library stops the book that is playing.**
  - Where: `lib/screens/library_screen.dart:66-78` (`_resume`), `lib/player/player_host.dart:249` and `:305`, and `lib/player/mini_player.dart:37`.
  - What happens: `open` / `openStream` with `autoplay:false` closes the current controller and saves the new book as last played. The mini player then hides, because `hasPlayed` is false. The headset button and the resume card now start the book that was only looked at.
  - Fix: switch controllers, and call `saveLastPlayed`, only on the first play. Until then, keep the old controller (and its mini player).

- [x] **P2: Changing a book's voice on the desktop leaves the phone download stuck and mixes voices.**
  - Where: `lib/state/chunk_downloader.dart:376` (the manifest is only built when `m == null || m.chunks.isEmpty`) and `lib/protocol/stream_source.dart:284` (`readOpus` ignores the voice).
  - What happens: the phone keeps asking for the old voice and sits on "Waiting for your computer…" forever. Playback alternates between the old voice and the new one.
  - Fix:
    - In `_cycle`, compare `doc.engineId` / `doc.voiceId` and the chunk ids with the manifest. If they differ, drop the saved parts and reset `_saved` / `_failedIds`.
    - `LocalFirstChunkSource` should use saved audio only when its voice matches.

- [x] **P2: A streamed book's saved position is milliseconds on an estimated timeline.**
  - Where: `lib/player/player_controller.dart:487` (`_savePosition`), `:270` (restore), and `lib/player/logic/stream_plan.dart:151`.
  - What happens: once the real durations replace the estimates, the same number of milliseconds points somewhere else. Reopening offline starts in the wrong place.
  - Fix: save `sentenceId` + `offsetS` (as `_pushPosition` already does), restore with `map.msForSentence`, and keep milliseconds only as a fallback.

- [x] **P2: Deleting a phone download dequeues the book on the desktop even when the desktop user queued it.**
  - Where: `lib/state/download_manager.dart:292-296`, `apps/api/app/routers/audio.py:475` (`DELETE /synthesis/all`) and `apps/desktop/src/phone/server.js:75`.
  - What happens: the dialog promises "It stays on your computer", but the computer stops preparing the book. There is also a race: an in-flight `_cycle` can re-POST and requeue the book.
  - Fix: have `POST synthesis/all` return `added: true|false`. The phone remembers that per book and sends the DELETE only if it added the book. Stop the downloader first (see the first bug).

- [x] **P1 (visual): In landscape, read-along scrolls the whole page, so the controls go off screen.**
  - Where: `lib/player/read_along_view.dart:68`. `Scrollable.ensureVisible` scrolls every ancestor, including the page `ListView` on short screens (`player_screen.dart:196-204`).
  - Fix: `_scroll.position.ensureVisible(ctx.findRenderObject()!, alignment: .3, ...)`.

- [x] **P1: A failed file download says "Retry to resume" but has no Retry button, only Dismiss.**
  - Where: `lib/screens/downloads_screen.dart:525-553` (`_TransferRow`).
  - Fix: add a Retry button.

- [x] **P3: Cancelling a finished export's transfer leaves a stuck row.**
  - Where: `download_manager.dart:467`, `:487`, and `export_tracker.dart:390`, `:413`.
  - What happens: the row shows "Ready — downloading…" forever. After a restart the file downloads again, and the `.part` file and `downloads/<jobId>/` are leaked.
  - Fix: on a user cancel, dismiss the tracked export (persisted) and delete the `.part` file and the folder.

- [x] **P3: The snackbar's "View" button throws after the player has closed.**
  - Where: `lib/player/book_actions.dart:82` and `:97`.
  - Fix: capture `final nav = Navigator.of(context)` before showing the snackbar.

## 2. Copy and errors (`$impeccable clarify` / `harden`)

- [x] **P1: The Downloads empty state (the default tab after pairing) names a menu item that doesn't exist.**
  - Where: `downloads_screen.dart:187`. The real item is "Download to this phone" in the player's ⋮ menu (`book_actions.dart:41`).
  - New copy:
    - Title: "Nothing on this phone yet"
    - Body: "To listen without your computer, open a book in the Library, tap ⋮ and choose Download to this phone. To download several, press and hold a book in the Library."
    - Button: "Go to Library"
  - Also fix the comment at `library_screen.dart:165`.

- [x] **P1: Raw exceptions and HTTP status codes are shown to users.** Send them through `friendly_error.dart` and use the summary + Details pattern (`widgets/export_error.dart`). Places:
  - `player_controller.dart:194` (`'Could not open …: $e'`) and `:256`. Copy: "This download couldn't be opened. Delete it and download it again."
  - `download_manager.dart:476-479`, shown at `downloads_screen.dart:479` and `:540`. Copy: "Download stopped. Tap Retry to continue from where it stopped."
  - `pair_screen.dart:64` and `:74`. Copy: "Couldn't pair. Keep Kotoba open on your computer, on the same Wi-Fi, and scan the code again."
  - `pair_uri.dart:40` and `:45`:
    - Version error: "This code is from a newer Kotoba. Update this app, then scan again."
    - Incomplete link: "That isn't a complete pairing link. Copy it again from Kotoba's Phone panel."
  - `library_screen.dart:247` (`(503)`). Copy for any 4xx/5xx: "Kotoba on your computer couldn't do that. Try again; if it keeps happening, restart Kotoba on your computer."

- [x] **P2: The Library empty state says "the button above"** (`library_screen.dart:614-625`).
  - Use ErrorState: title "No books yet", body "Books you add to Kotoba on your computer show up here. You can also send a PDF or EPUB from this phone.", button "Send a book".

- [x] **P2: Upload wording mixes three verbs.**
  - Where: `library_screen.dart:270`, `:471`, `:811`, `:838`.
  - Use "send" throughout:
    - Card header: "Sending to your computer"
    - Snackbar: "Sending 2 books to your computer"
    - Queued: "Waiting to send"
    - Failed: "Couldn't send. Try again"
    - Done: "Sent"
  - Also avoid "Queued", which clashes with the desktop's Queue.

- [x] **P2: Match the desktop's "Pause/Resume preparing" wording** (`downloads_screen.dart:400`, `:418`):
  - "Preparing is paused in Kotoba on your computer (Queue)."
  - "Waiting · preparing is paused on your computer"

- [x] **P2: The Downloads row menu is a check icon with tooltip "Downloaded"** (`downloads_screen.dart:859-867`).
  - Use `more_vert` with the tooltip 'Options for "<title>"', and put the downloaded status in the meta line.

- [x] **P3: Disabled player-menu items give no reason** (`player_screen.dart:150-155`). Add a subtitle "Needs your computer".

- [x] **P3: Inconsistent offline wording.** `player_screen.dart:286` says "Lost connection to Kotoba — retrying…". Use the shared "your computer" string from `stream_plan.dart:201`.

- [x] **P3: The waiting row says the same thing twice** ("Waiting for your computer to prepare the rest" plus "computer is still preparing 680 parts").

## 3. Accessibility (TalkBack)

- [x] **P1: The upload card's icon buttons have no tooltips** (`library_screen.dart:845-858`). Add:
  - "Try sending again"
  - "Remove from list"
  - "Cancel sending"

- [x] **P1: Library selection isn't exposed to TalkBack** (`widgets/doc_card.dart:61-99`).
  - Wrap the card in `Semantics(selected:, checked:, button: true, onTapHint: ...)`.
  - Make the "N selected" title a `liveRegion`.

- [x] **P2: The seek slider is 32dp and both sliders read as percentages** (`player_screen.dart:401-438`, and `:652` for speed).
  - Seek: `overlayRadius: 24`, and `semanticFormatterCallback: (v) => '${formatHms(v)} of ${formatHms(dur)}'`.
  - Speed: `speedLabel(v)`.

- [x] **P2: The Speed and Sleep chips need labels** (`player_screen.dart:582-607`):
  - "Playback speed, 1.25 times"
  - "Sleep timer, 12 minutes left" / "Sleep timer, off"

- [x] **P2: Section headers and inline errors.**
  - Section headers need `Semantics(header: true)`: `library_screen.dart:682`, `downloads_screen.dart:255`, `settings_screen.dart:15`.
  - Inline errors and status text need `Semantics(liveRegion: true)`: `pair_screen.dart:167-182`, `library_screen.dart:577-589`.

- [x] **P2: Read-along auto-scroll and its AnimatedSize ignore "Remove animations"** (`read_along_view.dart:68-73`, `:279`). Use `MediaQuery.disableAnimationsOf`.

- [x] **P2: Fixed heights clip at 2× text.**
  - Shelf chips are `SizedBox(height: 48)` (`library_screen.dart:667`). Scale the height with the text scaler.
  - The chapter list uses `itemExtent: 72` (`player_screen.dart:711`, `:862`). Make it scaler-aware and use `maxLines: 2`.
  - The number in the skip icon needs `TextScaler.noScaling` (`player/skip_icon.dart:36-44`).
  - The placeholder cover title should clamp its scaler (`widgets/cover.dart:123-127`).

- [x] **P2: Contrast.**
  - Light `onSurfaceVariant` #6E6E73 on surfaceContainerHigh is 4.42:1. Change it to **#68686D** in `theme/kotoba_theme.dart:43` and in DESIGN.md.
  - Slider and progress inactive tracks (outlineVariant) are 1.26:1. Use `cs.outline.withValues(alpha: .4)`.
  - The light read-along highlight (6% onSurface, `read_along_view.dart:256`) is about 1.1:1. Make it stronger.

## 4. Visual and Android conformance

- [x] **P2: Back while Library search is open exits the app.** In `library_screen.dart:561`, use `canPop: !_selecting && !_searching`.
- [x] **P2: Bookmarks are deleted with no Undo** (`screens/bookmarks_section.dart:75-80`, `widgets/bookmark_note_sheet.dart:307-310`). Add an Undo snackbar action.
- [x] **P2: Disabled switches look enabled.** The switch theme ignores `WidgetState.disabled` (`kotoba_theme.dart:212-224`).
- [x] **P2: Downloads section headers.** The Flexible title and Expanded divider split the space 50/50, which truncates "Preparing on your comput…" (`downloads_screen.dart:268-286`). Give the title priority. Also use titleMedium instead of the custom w600 weight (`:275`).
- [x] **P2: Failed export row.** Retry, Dismiss and Details are ragged in the trailing slot (`downloads_screen.dart:460-472`). Use an `OverflowBar` under the message.
- [x] **P2: `_PartsRow` has three trailing icons,** which squeezes the text to about 190dp. Play on row tap, and move pause/delete into a menu.
- [x] **P2: Offline, the Library doesn't show which books will play.**
  - Add an "on this phone" badge on covers (`doc_card.dart:110`) and an "On this phone" shelf (`logic/library_view.dart:24`).
  - Add a quiet "Offline · showing books on this phone" strip (`widgets/connection_banner.dart:229`).
  - Give the unreachable state a "See downloaded books" action (`library_screen.dart:590-601`).
- [x] **P2: The Continue progress bar is invisible on light placeholder covers** (`library_screen.dart:764-772`).
- [x] **P3: The player route opts out of the predictive-back preview** (`player_entry.dart:53-79`, custom `PageRouteBuilder`).
  - Open (2026-11-30): Flutter's `PredictiveBackPageTransitionsBuilder` can't wrap the custom slide-up without stacking two transitions. The options are to drop the slide-up for the stock `MaterialPageRoute` (predictive back for free), or to write our own back-gesture handling for the route. A design call.
  - Done (2026-12-05): own handling, slide-up kept. `PlayerBackGesture` hands the gesture's progress to the route, so the swipe plays the route's own slide-down/fade backwards; commit pops, cancel slides back up (`test/player_back_gesture_test.dart`). The manifest now opts in (`enableOnBackInvokedCallback`), so Android 13-15 get it too, not just 16+. Not yet tried on a device.
- [x] **P3: The Downloads tab badge uses error red to mean "busy"** (`home_shell.dart:77-80`). Covers are supposed to be the only colour.
- [x] **P3: Pairing content sits at the top** (DESIGN.md says centred; `pair_screen.dart:86`). The player without text has about 200dp of empty space (`player_screen.dart:220-233`).

## 5. Adaptivity (`$impeccable adapt`)

- [ ] **P2: Use a NavigationRail at widths ≥600dp, or in landscape with height <480** (`home_shell.dart:159-206`). Today landscape leaves about 190dp for content.
  - Won't do (2026-11-30): tried it, and the user prefers the bottom bar everywhere.
- [x] **P2: Use a medium or small app bar when the height is compact** (`library_screen.dart:552`).
- [x] **P2: Set maximum widths.**
  - Read-along: `maxWidth: 680`, centred.
  - QR scanner: `ConstrainedBox(maxWidth: 360)` (`pair_screen.dart:135`).
  - Pairing and settings columns: about 600.
- [x] **P2: The Library app bar overflows at 320dp with a long computer name** (`library_screen.dart:459-497`). Below 360dp, show only the connection dot.

## 6. Performance (`$impeccable optimize`)

- [x] **P1: The hidden Library tab rebuilds on every download tick.**
  - Cause: it listens to all of `deps.downloads` (`library_screen.dart:443`) and the tabs stay mounted in an IndexedStack (`home_shell.dart:54`).
  - Fix:
    - Listen to a "downloads set changed" notifier instead.
    - Throttle DownloadManager notifications to about 4 Hz (`download_manager.dart:207`).
    - Memoise the sorted and filtered lists.
- [x] **P1: Covers are decoded at full size and the byte cache never shrinks** (`widgets/cover.dart:8`, `:156-175`).
  - Add `cacheWidth` set to (width × dpr).
  - Put an LRU on `_coverCache`.
  - Pass `cachedCover()` as `initialData`, and memoise the future (`:144` creates a new future on every build).
- [x] **P1: The full player rebuilds the whole Scaffold about 10 times a second** (`player_screen.dart:106`). Scope ListenableBuilders to the slider, the time labels and the play button only.
- [x] **P1: Startup.**
  - `main.dart:37-140` awaits its startup steps one after another. Run the independent ones with `Future.wait`, and move `AudioService.init` and `deviceName` to after `runApp`.
  - `_loadBooks` (`download_manager.dart:165`) lists every book's `.opus` files on the UI isolate (`chunk_store.dart:343`). Restore finished books lazily from `size.json` and a saved part count.
- [x] **P1: Big JSON and the read-along index run on the UI isolate.** Move them to `Isolate.run`:
  - `text_source.dart:25`
  - `book_text_loader.dart:34`
  - `player_host.dart:30`
  - `chunk_store.dart:265`
  - `read_along.dart:108` (the index can be built twice: `read_along_model.dart:64`)
- [x] **P2: Read-along rebuilds spans for every built chunk on each tick** (`read_along_view.dart:119`, `:392-453`). Cache the spans, and rebuild only when the current chunk, sentence or word changes.
- [x] **P2: Downloads uses `ListView(children:)`, and `manifest.toDoc()` runs on every build** (`downloads_screen.dart:199`, `:729`). Use `ListView.builder` with per-row listeners.
- [x] **P2: The Library grid uses `SliverChildListDelegate`** (`library_screen.dart:330`) and calls `filterShelf` for every chip (`:655`). Switch to the builder delegate.
- [x] **P2: Battery.** Stop these when paused, in the background, or not playing:
  - the 4 s queue poll (`downloads_screen.dart:59`)
  - the connection kept open while paused (`player_host.dart:130`, `app_state.dart:218`)
  - the 3 s hello timer (`app_state.dart:452`)
  - the 30 s durations refresh (`stream_backend.dart:135`)
  - the 5 s `ListeningWatcher` (`listening_watcher.dart:67`)
- [x] **P2: Each finished book keeps its full manifest and its set of saved ids in memory** (`chunk_downloader.dart:112`). Release them once the book is complete.
- [x] **P3: Smaller items.**
  - Remove the unused `cupertino_icons` and `http_parser` packages.
  - The mini player has two nested ListenableBuilders (`mini_player.dart:35`, `:56`).
  - The download notification updates every 200 ms; throttle it to 1–3 s.
  - Use a binary search in `chapterIndexAt` (`timeline_map.dart:92`).

## 7. Docs

- [x] **Bring `apps/mobile/DESIGN.md` up to date.** It still says:
  - the tab order is Library, Downloads, Settings (Downloads is now first and the default)
  - there is a Book page
  - the read-along pane is 260px
  - there is a connection banner for connecting/searching

  Lines: 246, 249, 281-282, 288, 297.

## What to keep (works well)

- All colours are tokens in `kotoba_theme.dart`, and light and dark mirror each other.
- Edge-to-edge and insets are handled properly.
- The grid and the Continue rail are text-scale aware.
- The player route and skeletons honour Remove animations.
- The media notification and lock screen have chapter-aware controls.
- Confirmation copy is clear.
- Position updates are throttled to about 10 Hz.
- The word-timing cache is bounded.
