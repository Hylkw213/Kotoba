# Changelog

Notable changes, kept by hand. Newest entry first.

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
