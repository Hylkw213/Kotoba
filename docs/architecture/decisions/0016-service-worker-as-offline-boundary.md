# 16. The service worker is the offline isolation boundary

Date: 2026-09-22

## Status

Superseded by ADR 23 (2026-09-28): the mobile PWA has been removed and the
product targets the desktop only. This record is kept rather than deleted —
the isolation technique below is the reason the removal cost three small
edits instead of a week, and it is the right approach if offline support is
ever wanted again.

## Context

The phone app must work in airplane mode with the *real* reader — text,
word highlighting, tap-to-seek, chapter navigation — not a reduced offline
mode. The straightforward implementation threads an `isOffline` branch
through the API client, the prefetcher, the player and most components,
and doubles the state space of each.

## Decision

The service worker answers requests. It sits below the app's `fetch`, in
its own script and thread; if it answers correctly the core product never
learns offline exists. Consequently `api/client.ts`, `Prefetcher` and
`PlayerContext` contain **no offline branches at all**. Offline failure
modes are mapped onto errors the product already handles — a `410` the
prefetcher already understands, a `404` `ApiError` already surfaces —
rather than a parallel offline state machine.

## Consequences

- The offline feature is roughly 9,600 lines that the core tree is almost
  entirely unaware of.
- The isolation is enforced, not trusted: `src/` may import from `mobile/`
  only in `main.tsx`, behind a build flag, and `boundary.test.ts` scans the
  source and fails the build on any violation. With the flag off the
  desktop bundle contains no trace of the folder — verified by grep.
- The routing decision is a pure function (`routes.ts`) with the effectful
  shell (`sw.ts`) kept separate, so the whole routing table is unit-tested
  with plain objects and no `caches`/`self` fakery.
- Two deliberate exceptions to the boundary are recorded in the commits
  that made them.

## Source

`apps/web/mobile/README.md`, `apps/web/mobile/offline/routes.ts`,
`apps/web/mobile/sw.ts`, `apps/web/mobile/boundary.test.ts`
