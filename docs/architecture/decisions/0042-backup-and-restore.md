# 42. Backup and restore: one archive, swapped in at the next start

Date: 2026-12-19

## Status

Accepted. Builds on ADR 4 (files are the truth about audio) and ADR 14
(hand-written migrations).

## Context

There was no way to back up Kotoba or move it to another computer (#136).
Copying the data folder by hand misses changes (the database runs in WAL
mode), keeps absolute paths that point nowhere under another user name, and
is slow with hundreds of thousands of small audio files.

## Decision

- **One ZIP file**, written by the api: a manifest, a snapshot of the database
  made with SQLite's backup API, and every document's original file. Prepared
  audio and the files in the library folder are optional.
- **What Kotoba can make again stays out**: text, chunks, covers, pictures and
  logs were more than half of a real 1.3 GB library. A restored book without
  text goes through the normal extraction at the next start. Its sentence ids
  can differ if the text reader changed, so bookmarks are found by their quote,
  as after any re-extraction, and the sentence at the reading position goes
  along in a small `position.json`. Books with prepared audio in the backup do
  bring their text, because the audio belongs to it.
- **Voices the user made go in, always** (added 2026-12-20). A described or
  cloned voice can't be made again, and books refer to them. The engines keep
  them outside the data folder; only the recipes of blends and the files of
  saved voices are taken, not downloaded packs or unsaved tries. A damaged one
  is left out instead of failing the backup.
- **Files are checked against the snapshot.** Their times are listed before
  the snapshot and compared when they are copied. If a book's text was
  replaced in between, the backup starts over.
- **A restore is prepared next to the live library and swapped in at the next
  start**, before the database is opened. Unpacking, checking, migrating and
  rewriting paths all happen on the copy. The swap is a few renames in one
  file system, which can be repeated after a crash at any point. The old
  library is deleted only after the new one has opened; if it doesn't open,
  the old one comes back.
- **Voices are added, not replaced.** Those on the computer stay, matched by id:
  losing a cloned voice is worse than having one too many. They are copied to
  the engines' folders only after the restored library has opened, so going
  back to the old library leaves them alone, and before the api asks the
  engines for their voices, so they show up without another restart. If copying
  is interrupted or fails, the next start does it again.
- **The archive is untrusted.** Only names a backup can contain are unpacked,
  ids in the database that become file names are checked, stored paths are
  rebuilt from the document's id, and a database with triggers or views is
  refused. Voices are unpacked under exact names, with limits on size and
  number, and their recipes and recordings are checked.
- **The format version goes up when an older Kotoba can't read the file**, so
  that it asks for an update instead of calling the backup damaged. 3 added the
  voices. Older versions stay readable.
- **File paths come from native dialogs only.** The desktop's main process
  calls the routes that take a path; its proxy refuses them to the window.
- **The phone pairing stays out**, because it holds private keys.

## Consequences

- A restore needs room for both libraries for a moment.
- After a restore, books have to be read again before they open. That takes
  seconds to minutes per book; an opened book goes first.
- A restore replaces everything but the voices the user made; it can't merge.
- Books that were prepared in full, restored from a backup without audio, go
  back in the preparation queue.
- Settings the window keeps itself are in the backup through a fixed list of
  keys (`apps/web/src/lib/windowSettings.ts`). The theme and the choice of
  graphics card belong to the computer and are not.
- A restored voice of a voice model that isn't on or can't run here is there,
  but only shows up once that model does.
- `apps/api/app/services/own_voices.py` repeats the engines' file format. A new
  kind of voice, or a change to those files, needs a change there too.
- New columns that hold a path, or new folders under `data/`, need a thought
  in `apps/api/app/services/backup.py`.
- Without the desktop app (Docker, source) there is no button. Stop Kotoba and
  copy the data folder.
