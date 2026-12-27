# 52. A folder for each collection

Date: 2026-12-27

## Status

Accepted. Adds to ADR 50, which had books stay in the folder they are in.

## Context

Collections only existed in Kotoba's database. In a file manager, on an e-reader
or in a synced copy, the library folder was still one list. A book can be in
several collections, but a file is in one folder.

## Decision

- **A switch of its own**, in Settings > Storage, off by default
  (`settings.collection_folders`, `services/library_folders.py`). As in ADR 50, every
  move is shown before the first one, and the yes is per library folder.
- **The highest collection wins.** The user orders the collections already, in
  Manage, so that order also decides the folder. The other ways were worse:
  links don't work on Windows, USB sticks and most cloud drives, and the library
  scan doesn't follow linked folders; a copy in every folder takes space and
  would be imported as another book.
- **Only collections decide.** Books in none are not touched. `documents.home_path`
  has where a book was before Kotoba first moved it: it returns there when it
  leaves its last collection, or when the user undoes it all.
- **The user's own moves win.** `documents.placed_folder` has where Kotoba put the
  book. When it is elsewhere, the user moved it, and it stays until its
  collections ask for another folder.
- **Apart from the names of ADR 50.** Either can be on, and undone, without the
  other. So folder moves aren't in `library_moves`; they update the paths in it.
- **No folder without a book**, and Kotoba removes a collection's folder when it
  moves the last book out and nothing else is in it.
- **"Language learning" has no folder**: it is a flag on the book, not a
  collection the user made.

## Consequences

- Reordering, renaming or deleting a collection moves files.
- Word, text and Markdown files move too, unlike in ADR 50: here the user put
  that file in the collection.
