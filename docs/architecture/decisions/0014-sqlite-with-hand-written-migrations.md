# 14. SQLite with hand-written `user_version` migrations, no ORM

Date: 2026-09-12

## Status

Accepted. Amended 2026-12-21: two connections, see below (#165).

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

## Amendment: a connection for reading and one for writing (2026-12-21)

Every request and background task used to share one connection. A SQLite
transaction belongs to the connection, not to the coroutine that started
it, so a change that failed halfway was saved by the next commit of anyone,
and a commit in the middle of someone else's change saved half of it.

`open_db` now returns a `Database` with two connections:

- the **reader** (`db.execute`) is `query_only`: a write on it fails at once.
  It reads every result to the end, because an open cursor would keep the
  connection on an old view of the data.
- the **writer** is used only through `async with db.transaction() as tx`,
  one transaction at a time. An exception or a cancellation rolls it back
  before the next one may start.

Rules for writing:

1. A read that decides a write goes inside the transaction, on `tx`.
2. No engine calls, downloads, text extraction or other slow work inside a
   transaction. Do that first, then write.
3. A helper that writes takes `tx` and never commits. Only the outermost
   caller opens a transaction; nesting raises. `tx.savepoint()` is for a
   best-effort part that may fail without the rest.
4. Publish events, start tasks and wake the scheduler after the commit.
5. Files can't be rolled back. When deleting, commit the rows first, then
   delete the files, and leave a way to find what a crash leaves behind
   (`services/doc_files.py`).

Migrations run on one connection before the second is opened. Backup and
restore (ADR 42) open their own.

## Source

`apps/api/app/db.py`, `apps/api/app/schema.sql`
