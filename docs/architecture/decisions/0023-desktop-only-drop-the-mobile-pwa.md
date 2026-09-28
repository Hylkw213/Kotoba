# 23. The product targets the desktop; the mobile PWA is removed

Date: 2026-09-28

## Status

Accepted

Supersedes ADR 16.

## Context

An installable, offline-capable phone app was built as milestone M7 —
`apps/web/mobile/`, about 10,000 lines across 39 files: a service worker, an
IndexedDB store, a download manager, an offline outbox and a phone-shaped
shell around the desktop reader's own player. It worked, and it was
isolated well (ADR 16).

It is not what this app is for. Kotoba is used at a computer, and a second
target doubles the surface every playback, caching and position change has
to be reasoned about — for a single-user app whose user is not asking for
it.

## Decision

Delete the mobile PWA and build only for the desktop.

Removed: `apps/web/mobile/` in its entirety, the `VITE_MOBILE`-guarded
dynamic import in `src/main.tsx`, the PWA asset copy and the separate
service-worker build mode in `vite.config.ts`, the two mobile typecheck
scripts in `package.json`, and `ENV VITE_MOBILE=1` from the API's
Dockerfile.

Explicitly **not** removed, because they are desktop features that only
look mobile: `MediaElementEngine` and the `.webm` chunk route (MediaSource
playback, ADR 9) and `mediaSession.ts` (OS media keys, headsets, MPRIS).

## Consequences

- One shell, one build. `npm run build` is `tsc --noEmit && vite build`
  again, with no second Vite pass and no `sw.js`/`manifest.webmanifest` in
  `dist/`.
- The removal was cheap precisely because of how ADR 16 arranged things:
  the dependency ran one way (`mobile/` imported 14 modules from `src/`;
  `src/` knew it existed in a single guarded line), so nothing in the
  desktop app had to be untangled. 533 tests across 38 files pass
  unchanged.
- Offline playback, home-screen install and position sync from a phone are
  gone. Nothing replaces them.
- Should offline ever be wanted again, ADR 16 is kept as a superseded
  record because its central claim — put the boundary in the service
  worker, below the app's own `fetch`, and the product needs no offline
  branches — is what made this reversible in the first place.
- The code is recoverable from git history (milestone M7, sessions 11–12)
  if that decision is revisited.

## Source

`apps/web/src/main.tsx`, `apps/web/vite.config.ts`, `apps/web/package.json`,
`apps/api/Dockerfile`
