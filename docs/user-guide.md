# User guide

How to use Kotoba day to day. For installing, see the
[README](../README.md); for GPU and settings files, see
[configuration](configuration.md).

## Adding books

**PDF and EPUB**: both are dropped/uploaded the same way; each document's
Library entry shows a `PDF`/`EPUB` badge and, for EPUB, "N sections" in
place of "N pages" (`page_count` there is the EPUB's spine-document count,
not a print page count).

### Library folder

The Library tab (Settings, "Library folder path") scans a folder on your
machine for `*.pdf`/`*.epub` (other formats and KOReader's `.sdr` sidecar
folders are ignored) and imports each as a Library document. It runs once
at api startup and on the Library tab's **Rescan folder** button; there is
no file watcher. Syncs are serialized and a book is imported exactly once
per `library_book_id` (a sync also removes any duplicate imports it finds).
Extraction results live in `data/docs/<id>/` and are never redone unless
you press a book's re-extract button; at most 4 books extract at a time,
the rest show as **queued**, and anything that was mid-extraction when the
api stopped is re-queued automatically on the next start.

(In the Docker/source setup, the api container bind-mounts your home
directory read-write, so any path under it works with no `.env` change; see
`docker-compose.yml`.)

### Trash

Deleting a document (either tab) moves it to the **Trash** tab instead of
removing it right away: a document's own delete button, and `DELETE
/api/docs/{id}`, are both soft deletes (`documents.deleted_at`, see
`apps/api/app/services/trash.py`). Restore it from Trash any time within 7
days; after that a background purge (checked hourly) removes it for good:
the DB rows, `data/docs/<id>/`, and, for a Library book, the source file
itself off disk. A deleted Library book stays out of future syncs
(`library_ignored`) whether or not it has been purged yet, and Restore
un-ignores it too.

### Re-extract

Each Library item has a re-extract button that re-runs text extraction
against the document's already-stored source file (`POST
/api/docs/{id}/reextract`). Use it after a `textpipe` improvement to
rebuild a document's chapters/blocks without delete + re-upload, which
would otherwise lose its engine/voice/speed/skip settings, reading
position, and cached audio. Settings are preserved; the reading position is
kept only if its sentence id still exists in the freshly re-extracted text
(block/sentence ids are positional, so any change in block count/order
upstream of it renumbers everything after) and is cleared otherwise; cached
audio for chunks whose text is unchanged (same `text_hash`) stays usable.
The item shows `EXTRACTING` until it finishes.

## Reading and playback

**Skip toggles**: the player bar has "Skip: Captions / Footnotes / Tables /
Front matter" checkboxes next to the speed selector. Each toggles a
per-document setting (`PATCH /api/docs/{id}/settings`) that excludes blocks
of that kind from playback. Toggling one mid-playback doesn't stop or
rebuffer audio, it just takes effect from the next chunk onward. "Front
matter" (copyright page, bylines/affiliations, dedication; the `metadata`
block kind) is **on by default** for new documents, unlike the other three
toggles, which all default off, so an EPUB doesn't start by reading its
copyright page aloud.

**Keyboard shortcuts** (active whenever a document is open and the focus
isn't in a text field):

| Key | Action |
|---|---|
| `Space` | Play / pause |
| `←` / `→` | Previous / next sentence |
| `Shift+←` / `Shift+→` | Previous / next chapter |
| `↑` / `↓` | Speed up / down (0.1 steps) |
| `?` | Toggle this shortcut list |

**OS media controls**: play/pause/chapter-skip/seek±10s also work from
hardware media keys, a Bluetooth headset, and Linux MPRIS (`playerctl`), via
the browser's Media Session API.

**Default voice**: new documents pick up an app-level default (`Kokoro ·
Heart` at 1.0x, front matter skipped, out of the box) from `GET
/api/settings`, applied once at upload time. Change the defaults from the
Settings button in the sidebar header (`PUT /api/settings`): a voice picker
for the default engine/voice, a default speed selector, and default skip
toggles, all applied only to documents uploaded *after* the change. A
document you're already reading keeps its own settings, changeable as
always from the player bar.

**GPU sharing**: the same Settings dialog has a **GPU** section (Full /
Balanced / Paused), applied immediately, unlike the defaults above. See
[GPU sharing](configuration.md#gpu-sharing) for what each mode does. When
`paused`, a sticky notice appears in the sidebar ("Synthesis paused - GPU
free for other apps") with a one-click Resume.

## When audio gets generated

Nothing is synthesized just because a book exists or was opened. Audio is
generated in exactly two situations:

- **While a document is playing.** Press play and the scheduler
  forward-fills ahead of the playhead (the reader posts priority requests
  as it goes; pausing, closing the document or navigating away stops it;
  the server also expires the "playing" mark on its own after ~15 min
  without a request). What's already generated stays cached, so the next
  play of the same passage is instant.
- **Books you opt in.** Each library card has a *Generate* button (*Stop*
  while active, with a "generating" badge) that sets the document's
  `background_synthesis` flag (`PATCH /api/docs/{id}/settings`), and the
  Library tab has **Generate all** / **Stop all** (`POST
  /api/library/background-synthesis`) for every ready library book. The
  scheduler then works through those books whether or not anyone is
  reading, at the pace the GPU mode allows. The card's "N% generated" bar
  tracks progress; the button disappears at 100%.

Newer builds also have a per-book **audio mode** control in the reader's
top bar (stream, save, full; see
[ADR 33](architecture/decisions/0033-per-book-audio-mode.md)): *stream*
keeps only a 15-minute lookahead and deletes the audio afterwards, *save*
(the default) keeps the same lookahead and keeps the audio, *full* puts the
book in the generation queue.

Generated audio lives with the document in `data/docs/<id>/audio/` (per
engine/voice/speed) and is never regenerated unless the text changes
(re-extract) or you run `just prune` (source setup only). Where `data/`
is: see [configuration](configuration.md#where-data-lives).

## Exporting an audiobook

The Download button opens a dialog to export the whole document as an M4B
(with chapters) or MP3. Exports are always produced at 1.0x, regardless of
the document's live playback speed: 1.0x is cheaper to synthesize (no
`ffmpeg atempo` derivation pass) and lossless, and every audiobook app
already has its own speed control. Exports are written to
`data/docs/<id>/exports/`.

## Phone companion

The Android companion app plays your library on the phone. It pairs with
the desktop app once by scanning a QR code and afterwards reconnects on its
own over your local network. The desktop app lists paired phones and can
revoke them. Traffic goes over HTTPS with a pinned self-signed certificate
whose fingerprint travels in the QR code; the desktop app connects out to
the phone, so it opens no listening port itself.

To build or sideload the app, see [apps/mobile/README.md](../apps/mobile/README.md)
(release APK: `just mobile-apk`). The design is in
[phone-companion-plan.md](phone-companion-plan.md) and
[ADR 32](architecture/decisions/0032-phone-companion-lan-listener.md).
