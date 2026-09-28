# 14. SQLite with hand-written `user_version` migrations, no ORM

Date: 2026-09-12

## Status

Accepted

## Context

Single user, single box, no concurrent writers beyond the app's own tasks.
The heavy data — extracted text, chunk audio, exports — is files on disk;
the database holds metadata and job state.

## Decision

SQLite in WAL mode, accessed through `aiosqlite` with plain SQL, and
migrations applied by hand from `PRAGMA user_version` (currently 13).
`schema.sql` always holds the **full current** shape, so a fresh database
runs one file instead of replaying every historical migration, and each
change adds a matching `if version < N:` branch for existing databases.

## Consequences

- No ORM, no migration framework, no server process.
- Two things must be kept in step for every schema change — `schema.sql`
  and the migration branch — which is stated at the top of `schema.sql`.
- `schema.sql` became the de facto place where product decisions are
  recorded, because each column documents why it exists and what
  maintains it. Several ADRs here are transcriptions of comments in it.

## Source

`apps/api/app/db.py`, `apps/api/app/schema.sql`
