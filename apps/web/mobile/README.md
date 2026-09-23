# `apps/web/mobile/` — the offline mobile PWA

An installable, offline-capable phone app for Kotoba: browse the library,
download a book, and read *and listen* to it in airplane mode with the real
reader — text, word-level highlighting, tap-to-seek, chapter nav — with the
reading position syncing back when you land.

~9,600 lines across 38 files. Built as milestone M7; see
`~/.claude/plans/rippling-inventing-stearns.md` for the plan and
`PROGRESS.md`'s session 12 handoff for status.

---

## The one idea to understand first

**The service worker is the isolation boundary.**

It sits *below* the app's `fetch`, in its own script and its own thread. If it
answers correctly, the core product never learns that offline exists — its
fetches simply succeed. That is why `api/client.ts`, `Prefetcher` and
`PlayerContext` contain no offline branches at all.

The corollary shapes everything here: offline failure modes are mapped onto
error states the product **already has** (a `410` that `Prefetcher` already
understands, a `404` that `ApiError` already surfaces), rather than a parallel
offline state machine every component must know about.

---

## Isolation contract

The core `apps/web/src/` tree has **exactly one touchpoint**: a guarded
dynamic import in `src/main.tsx`, behind the `VITE_MOBILE` build flag. With
the flag off, the built desktop bundle contains no trace of this folder —
verified by grep, not just assumed.

- `mobile/` may import from `src/` freely.
- `src/` may import from `mobile/` **only** in `main.tsx`.
- `boundary.test.ts` scans the source and fails the build on any violation.

Two deliberate exceptions, both recorded in their commits:

- `src/index.html` gained `<meta name="color-scheme">`. Not a mobile concern —
  the desktop app had the identical white-flash-before-CSS bug, and a meta tag
  is the only thing read before a stylesheet parses.
- `mobile/tsconfig.json` needs `WebWorker` in `lib`, because `sw.test.ts`
  imports `sw.ts` and `exclude` does not stop *transitive* imports.

---

## Layout

```
mobile/
  entry.ts              shell selection + manifest/theme-color injection
  main-mobile.tsx       mobile React root; the "offer" banner
  sw.ts                 the service worker (separate Vite build → dist/sw.js)
  manifest.webmanifest  + icons/
  offline/
    routes.ts           PURE: url → strategy. The routing table.
    cacheKeys.ts        PURE: cache naming/versioning
    queue.ts            PURE: position outbox — coalescing, replay, conflict rule
    download.ts         PURE: chunk enumeration, verification, coverage math
    db.ts               IndexedDB (manifest + outbox)
    register.ts         SW registration, update policy, storage.persist()
    protocol.ts         app ↔ SW message types
  shell/
    MobileApp.tsx       topbar, routing, SSE wiring, download bar, preflight
    MobileReader.tsx    PlayerProvider + TextView + compact player
    MobileLibrary.tsx   search + the real Library grid
    DownloadButton.tsx  per-book download with progress
    Preflight.tsx       "Ready to fly?" readiness check
    mobile.css          scoped under .mobile-app
```

Every `offline/*.ts` follows the repo's **pure core + thin shell** convention
(`src/lib/panelResize.ts`, `src/player/needChunk.ts` are the models): all
decisions in pure functions taking injected dependencies, so they test under
vitest/jsdom with no browser and no real service worker.

---

## Service worker routing

| Request | Strategy | Offline |
|---|---|---|
| navigation | network-first when `onLine`, else cache-first | cached shell |
| `/assets/*` (hashed) | cache-first | cached |
| `audio/*.opus` + `.json` | cache-first, full URL (incl. `e`/`v`/`s`) as key | **synthesized `410`** |
| `GET /api/docs/{id}` | network-first, **outbox overlaid on both paths** | cached + overlay |
| `/text`, `/chunks` | cache-first, then network | synthesized `404` |
| `GET /api/docs` (library) | network-first, cached snapshot behind | last good list |
| `PUT .../position` | network-first; on failure queue + synthesize `200` | always "succeeds" |
| `/api/gpu`, `/api/jobs/*`, `/synthesis` | network-only, **fail fast** | fast failure |
| SSE (`text/event-stream`) | **not intercepted at all** | — |
| uploads, exports, engine control | network-only, untouched | normal rejection |

### Invariants that are bugs if changed

These each cost real debugging time. Do not "simplify" them.

1. **A cache-miss audio request returns a synthesized `410`, never a network
   error and never a `404`.** `Prefetcher` treats an unexpected status as a
   *silent* 2-second retry loop, forever, with nothing surfaced to the UI. A
   `410` routes into `_markFailed` → visible error + capped backoff. The
   `.webm` route added in M10.1 mirrors this contract byte-for-byte for the
   same reason.

2. **A cache miss is not evidence of being offline.** Audio and book JSON fall
   through to the network first; the synthesized `410`/`404` answers only a
   genuinely failed fetch. An earlier revision answered *every* miss with
   `410`, which made the installed shell downloaded-books-only even on a
   perfect connection — against a 58-book library that is strictly worse than
   the desktop app.

3. **`GET /api/docs/{id}` is overlaid from the outbox on the network path too,
   not just the cache fallback.** `resyncPositionFromServer` refetches the doc
   on `visibilitychange` and applies whatever comes back; a stale server copy
   would silently rewind the book. Overlaying only the offline path leaves a
   window a flapping connection will find.

4. **The activate sweep deletes stale shell caches by *name prefix*, never by
   version arithmetic.** It must be structurally impossible for it to reach a
   `book-*` cache. Downloaded books survive every deploy.

5. **Navigation is network-first while `onLine`.** Every build emits new hashed
   asset names and deletes the old ones, so an unconditionally cache-first
   navigation serves an old `index.html` whose `<script>` 404s — a blank page
   on a device that worked an hour earlier. The `onLine === false`
   short-circuit is what keeps offline boot instant: on a plane the device
   *knows*, so no request is issued and no timeout is waited out.

6. **SSE is never intercepted.** `respondWith` on a streaming request is risky
   across engines, and no component installs an `onError` handler, so failure
   is already silent.

---

## Storage

**Cache Storage**, split so a deploy can replace the shell without touching
books:

- `shell-v{BUILD_ID}` — `index.html` + hashed assets
- `book-{docId}` — `Document`, `text`, `chunks`, cover, images
- `book-{docId}-audio` — chunk audio + timing sidecars, keyed by full URL
- `library-v1` — last good `GET /api/docs`

**IndexedDB** `kotoba-mobile`: a `manifest` store (per-book download state) and
an `outbox` store (position writes, coalesced to one row per document).

**Two ordering rules, everywhere:**

- Write the **cache first, the manifest second**. "Manifest says downloaded,
  cache doesn't have it" is the harmful direction; the reverse is a harmless
  re-fetch.
- **Coverage is always derived from real `Cache.match`/`Cache.keys` presence**,
  never from a manifest flag. Chrome can evict the whole origin bucket with no
  event the SW can see, and a stale "downloaded" flag discovered at 30,000 feet
  is the exact failure this milestone exists to prevent.

---

## Download

Flip on `background_synthesis` → poll `GET /api/docs/{id}/synthesis` → fetch
and cache each chunk's audio + sidecar, plus text/chunks/cover/images.

- **Reaching the network needs a marker.** `handleAudio` is cache-first and
  synthesizes `410` on a miss, so a plain fetch from the download path would
  "succeed" at fetching nothing. Downloads mark requests with a `kotoba_dl`
  query parameter the router passes straight to the network — while caching
  under the **clean** URL, byte-for-byte what playback will later match.
  Caching under the marked URL is the easiest way to get this subtly wrong.
- **Verification is per-chunk, immediately**: the sidecar's `text_hash` against
  the cached `chunks.json`, mirroring the backend's own staleness check. That
  is what catches a re-extraction having moved chunk boundaries under
  already-downloaded audio. No audio checksums — they cost battery and catch
  nothing the above misses.
- **Partial books are first-class.** A half-downloaded book opens and plays
  what it has, and reports true coverage. Downloads resume from where they
  stopped, and concurrency is capped at 6 (roughly what mobile browsers allow
  per origin anyway).
- **Stale books prefer internal consistency over freshness**: if `chunks.json`
  changed server-side, keep serving the cached copy that matches the audio on
  hand and mark the book stale. Fresh text against stale audio silently
  desyncs highlighting.

---

## Update policy

`install` calls `skipWaiting()` unconditionally, so a deploy reaches the phone
on next launch — for a single-user app deployed by its own user, a fix that
never arrives is worse than an unrequested reload.

`controllerchange` reloads, with two guards: the first-ever one doesn't (there
is nothing to update *from*), and a reload is **deferred while audio is
playing**, via an injected predicate rather than this layer reaching into app
state. Deferred updates fall back to the "new version" prompt.

---

## Couplings with the core that are easy to break

- **`TextView` hardcodes `.reader-column-wrap`** as its scroll container for
  playback auto-follow. The mobile reader's scrollable element must carry that
  class. Do not rename it; do not "fix" `TextView`.
- **`PlayerProvider` is a singleton per mount** — it owns the engine,
  prefetcher, highlighter and tab lock in refs. Never render `<Reader />` and
  the mobile reader at the same time.
- **SSE subscriptions live in the shells, not the components.** The mobile
  shell re-establishes all three (global `engine.status`, per-doc `extract.*`,
  per-doc debounced `chunk.ready`) or that data never updates.
- **Components are prop-free and read the global Zustand store**, which is why
  the mobile shell can compose `PlayerProvider`/`TextView`/`PlayerBar` directly
  instead of forking them. Its entry chunk is ~15KB; everything else is shared
  with the desktop bundle.

---

## Known gaps

- **Background playback on a locked screen is unproven on hardware.** M9 routes
  real audio through the anchor `<audio>` element on browsers that need it, but
  headless Chromium cannot be screen-locked. Test on a real phone.
- **Playback speed above 1.0× sounds warbly** (JS time-stretching). M10 replaces
  it with the browser's native stretcher. 1.0× is unaffected — nothing is
  stretched there.
- **A page cannot colour Android's navigation bar in a browser tab** — only as
  an installed standalone PWA.
- **`storage.persisted()`** returns false in headless automation; it needs a
  real installed PWA to confirm. Preflight reports it honestly either way.

---

## Working on this

```sh
VITE_MOBILE=1 npm run build          # emits dist/sw.js at the ROOT (scope "/")
npx tsc --noEmit                     # core
npx tsc -p mobile/tsconfig.json      # mobile
npx tsc -p mobile/tsconfig.sw.json   # the service worker (WebWorker lib)
```

Tests run on `arch-server`, never the laptop. `just remote test` aborts at
textpipe on pre-existing failures before the web suite runs, so use:

```sh
KOTOBA_SERVER_DEV_DIR=aldea/Kotoba-<name> ./scripts/remote.sh --sync
ssh you@build-host 'cd aldea/Kotoba-<name>/apps/web && npm run test'
```

**Never pipe a verification command through `tail` and read `$?`** — you get
tail's exit code and a red run looks green.

---

## If you want this as a standalone app

It is *logically* standalone already (one touchpoint, its own build input,
deletable as a folder). It is **not** physically standalone: it imports 14
modules from `src/`.

```
api/client   api/sse   api/types   store/reader   store/audio
player/PlayerContext   player/constants
components/{Library,TextView,PlayerBar,Reader,EngineVoicePicker,icons}
lib/useEscapeToClose
```

Those are the app's whole player and data layer, not incidental helpers — and
depending on them is *why* the mobile shell is ~15KB instead of a fork that
drifts. Extraction therefore is not "move the folder"; it is:

1. lift the shared player/store/api layer into a workspace package
   (e.g. `packages/player`), consumed by both apps;
2. split the Vite build into two app builds over that package;
3. decide what happens to `Library`/`TextView`/`PlayerBar` — shared presentational
   components, or duplicated per app;
4. keep `boundary.test.ts`'s intent by inverting it: the package must not import
   from either app.

The honest trade: today's arrangement gets isolation *and* sharing at the cost
of living inside `apps/web`. A separate app buys independent deploys and a
cleaner dependency story, and costs a shared package to maintain plus the risk
that the two shells drift. Worth doing when the mobile app needs to ship on a
different cadence than the desktop one — not before.
