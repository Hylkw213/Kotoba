# 64. Audio on other drives

Date: 2027-01-02

## Status

Accepted

## Context

Audio and exports are most of what Kotoba stores, and a hard drive is fast enough
for them (24 kbps). All of it was in the data folder, next to the database, on
what is usually a small SSD. The user wants to choose, the way Steam does it: a
list of drives, a default, and games moved between them.

## Decision

- **Storage locations.** Kotoba's own folder, and any folder the user adds. On a
  drive with other things on it Kotoba makes its own folder. One is the default,
  for books that have no audio yet. A book is in one location as a whole, its
  audio and its exports.
- **A book on another drive has links in its own folder** (junctions on Windows):
  `docs/<id>/audio -> <location>/<id>-<random>/audio`. Everything that reads or
  writes audio goes on as before, and stored paths stay right. The links say
  where a book is; there is no second record that could disagree.
- **The list is in `storage.json`, not in the database**: it is about this
  computer, and a backup's database goes to others. After a restore, books go back
  to the drive they were on.
- **Moving is copy, then swap.** Most is copied while the book is in use. Then the
  locks of everything that changes audio are held, what changed is copied, and the
  folders are renamed into place. Every folder that may be left over is written
  down first, and deleted only when no book links to it, so it can be cut off
  at any moment; a swap that fails halfway is undone. A book that is exported or
  read in again waits.
- **A drive that isn't there** is recognised by a missing marker file in the
  location, so an empty mount point isn't taken for it. Its books are left alone: not
  made again, not counted as unprepared, not written to. New books then use
  Kotoba's own folder. What was cut off (an export, an import, database rows
  written without it) waits, and goes on when it is back (`AudioMoves._watch`).
- **A full drive holds up only its own books.**

## Consequences

- Code that deletes a book's audio must use `audio_store.remove_tree`, which
  follows the links; a plain `rmtree` leaves the files on the drive.
- Code that makes a book's `audio` or `exports` folder calls
  `audio_locations.ensure` first.
- Code that takes missing files as "this audio is gone" asks
  `audio_locations.is_away` after looking, not before.
- Voice models, the database and the books themselves stay in the data folder.
