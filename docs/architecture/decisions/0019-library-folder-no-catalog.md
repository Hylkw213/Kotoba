# 19. The library is a plain folder, auto-imported, with no external catalog

Date: 2026-09-20

## Status

Accepted

## Context

The books already exist on disk, in the user's own layout, and are also
read by KOReader on a Kindle. An import step per book was friction, and
adopting an external catalog (a Calibre `metadata.db`, say) would make that
tool's schema part of this app's contract.

## Decision

A recursive walk of one configured host folder for PDFs and EPUBs — no
catalog, no database of anyone else's. Anything new is imported
automatically at startup and on demand. The folder path is a live,
user-editable setting, validated to resolve under the host's home
directory, which is bind-mounted into the API container at the identical
path.

## Consequences

- Books stay the user's files in the user's layout; the app adds a row, not
  a copy.
- The bind mount is necessarily whole-`$HOME`-wide and read-write, because
  the path is a runtime setting and the trash purge must be able to delete
  a purged book's source file. The app only ever writes or deletes a path
  that resolved through the validated library path or the docs directory.
- Deletions need memory: a deleted library book records its id in
  `library_ignored` so a later sync cannot resurrect it, and that record is
  deliberately never cleaned up.
- KOReader's `.sdr` sidecars are read from the same folder, re-imported
  only when their mtime changes or the resolver version bumps, so a
  position moved inside the app is not clobbered by an unchanged sidecar.

## Source

`apps/api/app/services/library_scan.py`, `apps/api/app/services/library_sync.py`,
`apps/api/app/services/koreader_sidecar.py`, `docker-compose.yml`
