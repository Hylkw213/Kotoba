# 20. Deleting a document is reversible for a week

Date: 2026-09-21

## Status

Accepted

## Context

Deleting a document destroys extracted text, a full audio cache that may
represent hours of GPU time, and — for a library import — the user's own
source file. One misclick is expensive and irreversible.

## Decision

`DELETE /api/docs/{id}` sets `deleted_at` instead of removing anything. The
document disappears from every normal listing and lookup but is restorable.
An hourly loop permanently removes rows, the document directory, and a
library import's source file once the retention window has passed.

## Consequences

- The "is it deleted?" condition now lives in every listing and lookup
  path, which is a real cost paid in `routers/documents.py`.
- Trash entries keep occupying disk for the retention period.
- The purge loop must never let one bad row abort the batch or crash the
  loop, so every per-row failure is logged and skipped — the same rule the
  startup library sync follows.
- `finished` is deliberately independent of both `deleted_at` and
  `reading_progress`: only an explicit toggle changes it, so resuming
  playback never silently un-finishes a book.

## Source

`apps/api/app/services/trash.py`, `apps/api/app/routers/documents.py`,
`apps/api/app/schema.sql`
