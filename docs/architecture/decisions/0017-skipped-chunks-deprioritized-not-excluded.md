# 17. Skipped content is deprioritized, not excluded

Date: 2026-09-12

## Status

Accepted

## Context

Per-document toggles skip captions, footnotes, tables and front matter
during playback. The obvious implementation excludes those chunks from
synthesis entirely. But the toggles are cheap to flip, and a user who turns
footnotes back on mid-book would then wait for synthesis that could have
happened during idle time.

## Decision

Skippable-and-currently-skipped chunks are moved to the very end of *their
own document's* queue, never removed from it. A queued book is drained to
100% — its skipped chunks included — before the next queued book's backlog
starts at all.

## Consequences

- Toggling a skip setting mid-playback takes effect from the next chunk and
  never triggers a resynthesis wait.
- "Generate this book" means the whole book, so a book the user explicitly
  queued cannot sit at 90% forever while several other books' footnotes
  trickle along beside it.
- Some audio is generated that may never be played, spending GPU time and
  disk on content the user has told us to skip. That is the accepted price
  of the two properties above.
- Front matter is the one toggle that defaults **on** for new documents, so
  an EPUB does not open by reading its copyright page aloud.

## Source

`apps/api/app/services/scheduler.py`, `apps/api/app/schema.sql`
