/**
 * The service worker -- full M7.2 routing. Replaces the M7.1 stub (which
 * only handled navigations + SSE bail-out + shell precache/sweep); this
 * file adds the rest of the plan's routing table: cache-first immutable
 * audio with a synthesized 410 on a miss, network-first-with-fallback for
 * a single document, cache-only JSON/asset routes for downloaded-book
 * content, and bounded-timeout fail-fast handling for the endpoints that
 * are meaningless offline. All of the URL -> strategy DECISIONS live in
 * `./offline/routes.ts` (pure, unit-tested with no browser at all --
 * see `routes.test.ts`); this file is the thin shell that executes
 * whatever decision comes back, against the real `caches`/`fetch`.
 *
 * `self` here is a `ServiceWorkerGlobalScope`, not a browser `Window` --
 * this file compiles under `mobile/tsconfig.sw.json`
 * (`lib: ["ES2022", "WebWorker"]`), not the app's normal `DOM` lib, and
 * must stay import-clean of anything DOM-only (see that tsconfig's
 * comment, and CLAUDE.md's "Build mechanics" / the plan's "Hard
 * constraints" on why `tsc --noEmit` alone can't catch a mistake here).
 *
 * `__BUILD_ID__` is a `define`-inlined string constant, baked in by the
 * SW's own Vite build (`vite.config.ts`, `mode === "sw"`) -- see
 * `types.d.ts` for its ambient declaration.
 */

// TypeScript's `lib.webworker.d.ts` types the global `self` generically
// (it has to serve dedicated/shared/service workers alike); re-declaring
// it locally narrows it to the service-worker-specific globals
// (`clients`, `registration`, `skipWaiting`, ...) this file actually
// uses. This is the standard idiom for a TS-authored service worker, and
// only works because this file is already a module (it has a top-level
// `import` below) -- in a module, this *shadows* the ambient global
// rather than illegally redeclaring it.
declare const self: ServiceWorkerGlobalScope;

import type { Document, PositionUpdate } from "../src/api/types";
import type { ClientToSwMessage } from "./offline/protocol";
import { bookAudioCacheName, bookCacheName, isStaleShellCacheName, LIBRARY_CACHE_NAME, shellCacheName } from "./offline/cacheKeys";
import { deleteOutboxRow, getOutboxRow, listOutboxRows, openDb, putOutboxRow } from "./offline/db";
import {
  dequeuePosition,
  enqueuePosition,
  overlayPositionOnDocument,
  replayOutbox,
  type OutboxStore,
  type ReplayDeps,
} from "./offline/queue";
import {
  classifyRequest,
  NETWORK_TIMEOUT_MS,
  synthesizeAudioMiss,
  synthesizeBookJsonMiss,
  synthesizeDocMiss,
  synthesizeFailFast,
  type RequestDescriptor,
  type Strategy,
} from "./offline/routes";

// The current build's app-shell cache name -- see `cacheKeys.ts`'s file
// comment for why this is a SEPARATE prefix from every `book-*` cache,
// and why that separation is what makes `deleteStaleShellCaches` below
// structurally safe.
const SHELL_CACHE_NAME = shellCacheName(__BUILD_ID__);

// The one page this whole mechanism exists to serve offline. Every book
// URL (`#/doc/<id>`) is client-side-only routing (see `App.tsx`), so
// every navigation the app ever makes is a request for this exact same
// document -- caching it once covers every book.
const SHELL_DOCUMENT_URL = "/index.html";

/** Deliberately shorter than `NETWORK_TIMEOUT_MS`: this one is on the
 * critical path of the app opening at all, so a hung network must cost a
 * moment, not a stall. Offline it is never reached -- see
 * `handleNavigate`'s `navigator.onLine` short-circuit. */
const NAVIGATE_TIMEOUT_MS = 2000;

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      await precacheShell();
      // Always skip the wait and activate -- first install or the
      // hundredth deploy alike. An earlier revision only called
      // `skipWaiting()` when `self.registration.active` was null (i.e.
      // only ever the very first install this origin had seen); every
      // later deploy instead parked the new worker in "installed"/
      // "waiting" until a person noticed an update-available prompt and
      // explicitly approved it.
      //
      // That conditional was the wrong trade-off here. This is a
      // single-user app, deployed by the person who is also its only
      // user, usually while actively iterating on it. "Wait for
      // approval" meant every deploy after the first landed on the
      // server but NOT on the phone -- old HTML, old JS, old service
      // worker, no visible sign anything was stale -- until someone
      // happened to notice a small "Update" button. In practice that
      // meant testing a fix, seeing it not work, and not knowing whether
      // the fix was wrong or simply hadn't reached the device; the only
      // reliable escape was clearing site data. A fix that doesn't reach
      // the device is worse than a reload it didn't ask permission for.
      //
      // Skipping the wait here only controls WHEN this worker becomes
      // the active one -- it does not, by itself, interrupt anything
      // already open. `clients.claim()` in `activate` below is what
      // hands already-open tabs to the new worker, and that in turn only
      // fires `controllerchange` on them -- whether THAT actually
      // reloads a given tab (the part that could interrupt playback
      // mid-chapter) is `offline/register.ts`'s call, via its
      // `shouldDeferReload` predicate. This handler's job stays narrowly
      // "get the new code installed and active as fast as possible";
      // whether a human notices, and when, is decided one layer up.
      await self.skipWaiting();
    })(),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      await deleteStaleShellCaches();
      // `install` (above) now calls `skipWaiting()` unconditionally, so
      // this worker reaches "activating" immediately after installing --
      // there is no more "parked in waiting" state for most deploys to
      // sit in. `clients.claim()` is what makes that newly-active worker
      // take over any ALREADY-OPEN tab's requests (a *fresh* navigation
      // picks up the latest active worker on its own regardless); doing
      // so is also what fires `controllerchange` on each of those tabs,
      // which is `offline/register.ts`'s signal to decide -- per tab,
      // via its injected predicate -- whether reloading right now is
      // safe.
      await self.clients.claim();
    })(),
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const descriptor: RequestDescriptor = {
    url: req.url,
    method: req.method,
    mode: req.mode,
    accept: req.headers.get("accept") ?? "",
  };
  const strategy = classifyRequest(descriptor, self.location.origin);
  // `"bypass"` (cross-origin, SSE, or an uncategorized same-origin
  // request -- see `routes.ts`) means: don't call `respondWith` AT ALL.
  // This is deliberately not "respondWith(fetch(request))" -- the two
  // look equivalent but aren't: never intercepting is guaranteed
  // byte-identical to this service worker not existing for that request,
  // where a `respondWith(fetch(...))` re-derives a new request/response
  // pair that could subtly diverge (redirect handling, an in-flight body
  // stream, ...). Untouched is safer than "same effect, extra code path".
  if (strategy.kind === "bypass") return;
  event.respondWith(executeStrategy(strategy, req));
});

self.addEventListener("message", (event) => {
  // `{ type: "replayOutbox" }` is NOT part of `ClientToSwMessage`
  // (`offline/protocol.ts`) -- that union is owned by M7.1/register.ts's
  // update-prompt flow, outside this unit's file ownership, so this
  // message shape is declared locally instead of widening it. Any shell
  // code that wants to trigger a replay posts exactly this shape to the
  // controlling worker (`navigator.serviceWorker.controller.postMessage({
  // type: "replayOutbox" })`) -- there is deliberately no UI for this in
  // M7.3 (see this unit's brief); it's the fallback trigger for browsers
  // without Background Sync (the `sync` listener below), and a manual
  // "sync now" affordance a later unit can wire up without touching this
  // file again.
  const data = event.data as ClientToSwMessage | { type: "replayOutbox" } | undefined;
  // Under the current auto-activate policy (see `install` above), a new
  // worker already calls `skipWaiting()` on itself, unprompted -- this
  // message is no longer what MAKES an update happen. It survives as a
  // defensive fallback that `offline/register.ts`'s `applyUpdate()`
  // still sends: if some future change (or a browser quirk this file's
  // author didn't anticipate) ever DOES leave a worker genuinely parked
  // in `registration.waiting`, this is still the way to nudge it
  // forward. Otherwise it's a harmless no-op -- `self.skipWaiting()` on
  // a worker that's already active does nothing.
  if (data?.type === "skipWaiting") void self.skipWaiting();
  if (data?.type === "replayOutbox") event.waitUntil(runOutboxReplay());
});

/**
 * The Background Sync API's `SyncEvent` isn't part of TypeScript's
 * shipped `"WebWorker"` lib (it's a Chrome-only, not-yet-standardized
 * API) -- this is the minimal shape this file actually reads off it.
 * Declared locally rather than pulling in a `@types` package for one
 * event name; `ExtendableEvent` (the real base interface `SyncEvent`
 * extends) IS in the shipped lib and is what supplies `waitUntil`.
 */
interface SyncEventLike extends ExtendableEvent {
  tag: string;
}

/** Tag registered by the shell (`navigator.serviceWorker.ready.then(reg =>
 * reg.sync.register(POSITION_SYNC_TAG))`, outside this unit's ownership)
 * when a queued position write fails -- the browser then fires `sync`
 * with this tag once connectivity is back, even if no tab is open. Where
 * Background Sync isn't available (desktop Safari/Firefox, and this repo
 * never registers a SW on desktop anyway -- see the plan's "Reachability"
 * -- but also some older Android WebViews), the `message` handler above
 * is the fallback trigger. */
export const POSITION_SYNC_TAG = "kotoba-position-outbox-replay";

self.addEventListener("sync", (event) => {
  const syncEvent = event as SyncEventLike;
  if (syncEvent.tag === POSITION_SYNC_TAG) syncEvent.waitUntil(runOutboxReplay());
});

// ---------------------------------------------------------------------
// Position outbox (M7.3): `handlePosition` (the "position" Strategy
// executor), the outbox overlay `handleDoc` applies at its two seams, and
// replay-on-reconnect. `queue.ts` owns the pure ordering/coalescing/
// replay DECISIONS; everything here is the thin shell wiring those
// decisions to the real `db.ts` (IndexedDB) and a real `fetch`, exactly
// like the rest of this file wires `routes.ts`'s decisions to `caches`.
// ---------------------------------------------------------------------

/** Lazily-opened, memoized IndexedDB connection -- opened once per SW
 * lifetime (not once per request) since a service worker can field many
 * requests while alive and each `indexedDB.open` is a real connection.
 * `vi.resetModules()` in `sw.test.ts`'s `beforeEach` gives every test a
 * fresh module instance, so this module-level cache never leaks a stale
 * (fake) connection across tests. */
let dbPromise: Promise<IDBDatabase> | null = null;
function getDb(): Promise<IDBDatabase> {
  if (!dbPromise) dbPromise = openDb();
  return dbPromise;
}

/** Adapts `db.ts`'s `IDBDatabase`-taking outbox CRUD to `queue.ts`'s
 * `OutboxStore` -- the seam `queue.ts`'s pure ordering/coalescing/replay
 * functions are written against. This is the ONLY place those two files
 * meet; `queue.test.ts` exercises the pure side with an in-memory fake of
 * this same interface, never a real `IDBDatabase`. */
function outboxStoreFor(db: IDBDatabase): OutboxStore {
  return {
    get: (docId) => getOutboxRow(db, docId),
    put: (record) => putOutboxRow(db, record),
    delete: (docId) => deleteOutboxRow(db, docId),
    list: () => listOutboxRows(db),
  };
}

/** Builds the `GET /api/docs/{docId}` cache key/URL from a `PUT .../position`
 * request's own URL -- the two share an origin and docId, and the doc
 * cache (`handleDoc`) keys its entry on exactly that GET request's URL
 * (no query string -- see `routes.ts`'s `DOC_RE`). Stripping the known
 * `/position` suffix avoids re-deriving the URL from `self.location.origin`
 * + docId, which would silently diverge if the two paths' prefixes ever
 * do. */
function docUrlFromPositionRequestUrl(positionRequestUrl: string): string {
  return positionRequestUrl.replace(/\/position(?:[?#].*)?$/, "");
}

/**
 * `PUT /api/docs/{docId}/position`. Tries the real network PUT first,
 * bounded by `NETWORK_TIMEOUT_MS` (same Tailscale-hang concern as
 * `handleDoc`/`handleFailFast`).
 *
 * **On success**: the real response passes through UNMODIFIED (the store
 * writes it straight into `currentDoc` -- see `store/reader.ts`'s
 * `updatePosition`), a copy is mirrored into the cached `GET
 * /api/docs/{docId}` `Document` (so a later cache-fallback `GET` reflects
 * it too, without waiting for that doc to itself be re-fetched), and any
 * previously-queued outbox row for this doc is cleared -- a fresh server
 * ack supersedes a stale queued write; keeping both around would let the
 * queued one later replay OVER this newer ack.
 *
 * **On failure** (network error/timeout -- NOT a reachable server's own
 * non-ok response, same distinction `handleDoc` draws): the write is
 * coalesced into the IndexedDB outbox (`queue.ts`'s `enqueuePosition`)
 * and a synthesized `200` is returned carrying the cached `Document`
 * shallow-patched with the new position (`overlayPositionOnDocument`) --
 * see the plan's non-negotiable #4. The store cannot tell this apart from
 * a real server ack; that's the entire point.
 *
 * This is the one place that WRITES the outbox; `handleDoc`'s two seams
 * only READ it (overlay), and `runOutboxReplay` (below) drains it.
 */
export async function handlePosition(request: Request, docId: string): Promise<Response> {
  const update = (await request.clone().json()) as PositionUpdate;
  const bookCache = await caches.open(bookCacheName(docId));
  const docUrl = docUrlFromPositionRequestUrl(request.url);
  const store = outboxStoreFor(await getDb());

  try {
    const res = await fetchWithTimeout(request, NETWORK_TIMEOUT_MS);
    if (res.ok) {
      await bookCache.put(docUrl, res.clone());
      await dequeuePosition(store, docId);
    }
    // A reachable server's own non-ok response (e.g. a validation error)
    // is returned as-is, same "server is reachable, its answer is
    // authoritative" rule `handleDoc` follows -- don't queue, don't
    // synthesize.
    return res;
  } catch {
    const row = await enqueuePosition(store, docId, update, Date.now());

    const cached = await bookCache.match(docUrl);
    if (!cached) {
      // This doc's `Document` was never fetched at all while online --
      // opening a book always GETs it first, so this should be rare, but
      // fail safe (503, same shape as `fail-fast`) rather than fabricate
      // a `Document` from nothing.
      return jsonResponse(synthesizeFailFast());
    }
    const baseDoc = (await cached.json()) as Document;
    return jsonResponse({ status: 200, body: overlayPositionOnDocument(baseDoc, row) });
  }
}

/** Replays the whole outbox with real network PUTs -- see `queue.ts`'s
 * `replayOutbox` for the ordering/client-wins rules. Triggered from the
 * `sync` and `message` listeners above. `putPosition` deliberately
 * constructs a fresh `PUT` rather than reusing anything from the failed
 * attempt (there's nothing to reuse -- that `Request` object is long
 * gone by the time reconnect happens). */
async function runOutboxReplay(): Promise<void> {
  const store = outboxStoreFor(await getDb());
  const deps: ReplayDeps = {
    listRows: () => store.list(),
    deleteRow: (docId) => store.delete(docId),
    putPosition: async (docId, row) => {
      const res = await fetch(`/api/docs/${docId}/position`, {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({
          position_sentence_id: row.position_sentence_id,
          position_offset_s: row.position_offset_s,
        }),
      });
      if (!res.ok) throw new Error(`replay PUT /api/docs/${docId}/position failed: ${res.status}`);
      // Mirror the ack into the cached Document too, same as
      // `handlePosition`'s live-success path -- otherwise a doc opened
      // right after a successful background replay (no `handleDoc` GET
      // in between) would still show the pre-replay cached position until
      // something else refreshes it.
      const bookCache = await caches.open(bookCacheName(docId));
      const docUrl = `${self.location.origin}/api/docs/${docId}`;
      await bookCache.put(docUrl, res.clone());
    },
  };
  await replayOutbox(deps);
}

/** Overlays a queued outbox row (if any) onto `res`'s `Document` body --
 * see the plan's non-negotiable #3. Called from BOTH of `handleDoc`'s
 * return points (fresh network response AND cache-fallback response): a
 * flapping connection that happens to succeed this particular `GET` must
 * not open a window where an un-overlaid, stale-position `Document`
 * reaches `resyncPositionFromServer` just because THIS fetch answered --
 * whether a local write is still queued is what's authoritative, not
 * whether this one request happened to be online. */
async function overlayOutboxOntoDocResponse(res: Response, docId: string): Promise<Response> {
  const db = await getDb();
  const row = await getOutboxRow(db, docId);
  if (!row) return res;
  const doc = (await res.clone().json()) as Document;
  return jsonResponse({ status: 200, body: overlayPositionOnDocument(doc, row) });
}

// ---------------------------------------------------------------------
// App shell: precache, activate-time sweep, navigation handling.
// Unchanged in shape from the M7.1 stub -- see that file's history for
// why cache-first (not network-first-with-race) is the deliberate call
// for navigations, and why a per-navigation revalidate was rejected in
// favor of the browser's own SW-script update detection.
// ---------------------------------------------------------------------

async function precacheShell(): Promise<void> {
  const cache = await caches.open(SHELL_CACHE_NAME);
  // `cache: "reload"` bypasses the browser's HTTP cache, so precaching
  // can't itself precache something stale the browser happened to have
  // lying around from a previous deploy.
  const indexResponse = await fetch(SHELL_DOCUMENT_URL, { cache: "reload" });
  if (!indexResponse.ok) {
    throw new Error(`shell precache: ${SHELL_DOCUMENT_URL} responded ${indexResponse.status}`);
  }
  const html = await indexResponse.clone().text();
  await cache.put(SHELL_DOCUMENT_URL, indexResponse);

  await Promise.all(
    extractAssetUrls(html).map(async (url) => {
      const res = await fetch(url, { cache: "reload" });
      // Best-effort per asset: one missing/broken file shouldn't fail
      // the whole install and leave the shell entirely uncached --
      // `index.html` alone still renders *something*. M7.4's Preflight
      // screen is where genuinely incomplete shell caching becomes
      // visible on the ground, not a thrown `install` here.
      if (res.ok) await cache.put(url, res);
    }),
  );
}

/**
 * Pure: pulls every `/assets/...` URL referenced by a `src=`/`href=` in
 * the built `index.html` (the module script tag, the stylesheet link,
 * any modulepreload hints). No build-time manifest needed -- the built
 * HTML already names every hashed file the shell needs, so re-reading it
 * here keeps this in sync with the app build automatically, with no
 * coordination between the two separate Vite builds required.
 */
export function extractAssetUrls(html: string): string[] {
  const urls = new Set<string>();
  const re = /(?:src|href)="(\/assets\/[^"]+)"/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(html))) urls.add(m[1]);
  return [...urls];
}

/** Deletes every OTHER `shell-*` cache -- never anything outside that
 * prefix (see `cacheKeys.ts`'s `isStaleShellCacheName`), which is what
 * makes it structurally impossible for this to ever touch a `book-*`
 * cache no matter what bug this function might otherwise have. */
async function deleteStaleShellCaches(): Promise<void> {
  const keys = await caches.keys();
  await Promise.all(
    keys.filter((name) => isStaleShellCacheName(name, __BUILD_ID__)).map((name) => caches.delete(name)),
  );
}

/** The app shell for a navigation.
 *
 * NETWORK-FIRST while the device believes it is online, cache-first when
 * it does not. An earlier revision was unconditionally cache-first, which
 * broke real devices:
 *
 * Every build emits new hashed asset filenames and the old ones stop
 * existing on the server. A client that had an older `index.html` in its
 * shell cache kept being served that HTML, while its `<script>` pointed
 * at `/assets/index-OLD.js` -- 404 once `activate` had swept the old
 * shell cache that used to hold it. The result is a blank page, on a
 * device that was working an hour earlier, with no way out but clearing
 * site data. Observed twice on a real phone across a run of deploys.
 *
 * Going to the network first when online keeps the HTML and the asset
 * hashes it names from ever coming from different generations. The
 * `navigator.onLine === false` short-circuit is what preserves the
 * instant-offline-boot this handler exists for: on a plane the device
 * knows it is offline, so there is no request and no timeout to wait
 * out. `onLine === true` is unreliable (it means "a network interface is
 * up", not "the server is reachable" -- a Tailscale tunnel with no route
 * reports true), which is exactly why the network attempt is bounded by
 * a timeout and falls back to the cache rather than trusting the flag.
 */
export async function handleNavigate(): Promise<Response> {
  const cache = await caches.open(SHELL_CACHE_NAME);

  const believesOnline = typeof navigator === "undefined" || navigator.onLine !== false;
  if (believesOnline) {
    try {
      // Fetched by URL string, not `new Request(...)`: every other
      // network call in this file already does the same, and a relative
      // string is what both a real service worker (resolved against its
      // scope) and the test environment accept.
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), NAVIGATE_TIMEOUT_MS);
      let fresh: Response;
      try {
        fresh = await fetch(SHELL_DOCUMENT_URL, { signal: controller.signal });
      } finally {
        clearTimeout(timer);
      }
      if (fresh.ok) {
        // Keep the cached shell in step with what we just served, so the
        // offline copy is the same generation as the assets on disk.
        await cache.put(SHELL_DOCUMENT_URL, fresh.clone());
        return fresh;
      }
    } catch {
      // Unreachable or too slow -- fall through to whatever we have.
    }
  }

  const cached = await cache.match(SHELL_DOCUMENT_URL);
  if (cached) return cached;
  // Nothing cached yet: the only way this happens is a navigation that
  // races `install` itself (a controlling SW can't exist before its
  // first registration completes, so the very page that registers it
  // was never intercepted by it -- this only matters for a *second* tab
  // opened before `install` finishes). Go to the network; if that also
  // fails there is truly nothing to serve, and the browser's own
  // offline error is the right thing to show.
  return fetch(SHELL_DOCUMENT_URL);
}

// ---------------------------------------------------------------------
// The M7.2 routing table proper. One handler per `Strategy` variant from
// `routes.ts`; `executeStrategy` is the only place that maps one to the
// other, so the mapping itself stays easy to audit against the plan's
// table.
// ---------------------------------------------------------------------

/** Every `Strategy` EXCEPT `"bypass"` -- the `fetch` listener above never
 * calls this for a bypass (it returns before `respondWith`), so this
 * function doesn't need (and, per `noFallthroughCasesInSwitch`, can't
 * usefully have) a bypass case at all. */
type InterceptedStrategy = Exclude<Strategy, { kind: "bypass" }>;

function executeStrategy(strategy: InterceptedStrategy, request: Request): Promise<Response> {
  switch (strategy.kind) {
    case "shell-navigate":
      return handleNavigate();
    case "shell-asset":
      return handleShellAsset(request);
    case "audio":
      return handleAudio(request, strategy.docId);
    case "doc":
      return handleDoc(request, strategy.docId);
    case "position":
      return handlePosition(request, strategy.docId);
    case "book-json":
      return handleBookJson(request, strategy.docId, strategy.resource);
    case "book-asset":
      return handleBookAsset(request, strategy.docId);
    case "docs-list":
      return handleDocsList(request);
    case "fail-fast":
      return handleFailFast(request);
    default: {
      // Exhaustiveness guard: if `Strategy` ever grows a variant without a
      // case above, this is a compile error (`strategy` narrows to
      // `never`), not a silent runtime fall-through with no response.
      const exhaustive: never = strategy;
      throw new Error(`sw.ts: unhandled routing strategy ${JSON.stringify(exhaustive)}`);
    }
  }
}

/** `/assets/*` (Vite hashed, content-addressed). Cache-first from the
 * current shell cache; a genuine miss falls through to the network and,
 * if that succeeds, opportunistically backfills the cache -- safe
 * specifically BECAUSE the name is content-hashed: there is only ever one
 * possible response body for a given URL, so "cache it a little late" and
 * "cache it at install time" are indistinguishable outcomes. */
export async function handleShellAsset(request: Request): Promise<Response> {
  const cache = await caches.open(SHELL_CACHE_NAME);
  const cached = await cache.match(request);
  if (cached) return cached;
  const res = await fetch(request);
  if (res.ok) await cache.put(request, res.clone());
  return res;
}

/** `GET /api/docs/{docId}/audio/{chunkId}.opus|.json?e=&v=&s=`.
 * Cache-first from `book-{docId}-audio`, keyed by the request as-is (the
 * default `Cache` key includes the full URL, query string and all, so the
 * `e`/`v`/`s` triple is naturally part of cache identity -- a second
 * voice/engine/speed for the same chunk id just doesn't collide, no extra
 * key-building needed here).
 *
 * On a miss, this NEVER falls through to the network -- unlike
 * `handleShellAsset`/`handleBookAsset`. That asymmetry is deliberate: see
 * `routes.ts`'s `synthesizeAudioMiss` for the full reasoning (in short: a
 * bare network attempt that itself 404s/errors would be indistinguishable
 * from the "gave up forever, silent infinite retry" failure mode
 * `Prefetcher.ts` has for a raw error -- returning our OWN synthesized 410
 * unconditionally is what guarantees that never happens, online or off). */
export async function handleAudio(request: Request, docId: string): Promise<Response> {
  const cache = await caches.open(bookAudioCacheName(docId));
  const cached = await cache.match(request);
  if (cached) return cached;

  // Not downloaded. ONLINE, fall through to the real API: a phone with
  // this shell installed must still be able to play a book the user
  // hasn't taken offline, which is most of a 58-book library. An earlier
  // revision answered every miss with the synthesized 410 below, which
  // made the installed shell downloaded-books-only even on a perfect
  // connection -- found by driving the deployed app in a real mobile
  // browser, invisible to every unit test.
  //
  // The response is deliberately NOT written to the cache: the download
  // manager owns every write to `book-*-audio`, so coverage stays
  // honest (see `download.ts` -- coverage is derived from real cache
  // keys, and opportunistic write-back here would inflate it with
  // whatever happened to be played once).
  try {
    return await fetchWithTimeout(request, NETWORK_TIMEOUT_MS);
  } catch {
    // Genuinely unreachable -- now the 410 is the right answer. Never a
    // network error and never a 404: `Prefetcher` treats an unexpected
    // status as a silent 2s retry forever with nothing surfaced, while a
    // 410 routes into `_markFailed` -> visible error + capped backoff.
    return jsonResponse(synthesizeAudioMiss());
  }
}

/** `GET /api/docs/{docId}/text` or `/chunks`. Cache-ONLY (no network
 * fallback at all -- these only ever exist in `book-{docId}` because
 * M7.4's download flow put them there deliberately; a network fetch here
 * would defeat the whole "predictable, downloaded-ahead-of-time" model
 * this cache is for). A miss is a synthesized 404, not a thrown error --
 * see `routes.ts`'s `synthesizeBookJsonMiss` for why that shape matches
 * what `api/client.ts`'s `request()` already knows how to turn into an
 * `ApiError`. */
export async function handleBookJson(
  request: Request,
  docId: string,
  resource: "text" | "chunks",
): Promise<Response> {
  const cache = await caches.open(bookCacheName(docId));
  const cached = await cache.match(request);
  if (cached) return cached;

  // Same reasoning as `handleAudio`: online, an undownloaded book must
  // still open. Cache-only here meant `/text` and `/chunks` 404'd for
  // every book the user hadn't downloaded, and the reader rendered a
  // misleading "Extracting..." for a document that was actually `ready`.
  // Not written back to the cache -- `download.ts` owns `book-*` writes.
  try {
    return await fetchWithTimeout(request, NETWORK_TIMEOUT_MS);
  } catch {
    return jsonResponse(synthesizeBookJsonMiss(resource));
  }
}

/** `GET /api/docs/{docId}/cover` or `/images/{name}`. Cache-first from
 * `book-{docId}`, else a genuine network fetch with NO synthesized
 * fallback and NO opportunistic write-back -- see `routes.ts`'s
 * `book-asset` variant comment for both of those calls. The app's
 * existing `<img onError>` already handles a failed/missing image; this
 * handler doesn't need to invent anything. */
/** `GET /api/docs` -- the library list. Network-first so an online
 * session is always current, with the last good response kept so the
 * library still lists something offline. Unlike book content this IS
 * written back on every success: it is one small JSON document, it has
 * no bearing on download-coverage accounting, and a snapshot that is one
 * session stale is far better than an empty library that claims you have
 * no books at all. */
export async function handleDocsList(request: Request): Promise<Response> {
  const cache = await caches.open(LIBRARY_CACHE_NAME);
  try {
    const res = await fetchWithTimeout(request, NETWORK_TIMEOUT_MS);
    if (res.ok) await cache.put(request, res.clone());
    return res;
  } catch {
    const cached = await cache.match(request);
    if (cached) return cached;
    throw new Error("offline and no cached library list");
  }
}

export async function handleBookAsset(request: Request, docId: string): Promise<Response> {
  const cache = await caches.open(bookCacheName(docId));
  const cached = await cache.match(request);
  if (cached) return cached;
  return fetch(request);
}

/** `GET /api/docs/{docId}` exactly. Network-first with a bounded timeout,
 * falling back to `book-{docId}`'s cached copy -- and writing a
 * successful live response back into that same cache, so the fallback
 * stays as fresh as the last time the document was actually reachable.
 *
 * Only a THROWN fetch (a real network failure, or `fetchWithTimeout`
 * giving up) triggers the cache fallback -- a resolved-but-non-ok
 * response (e.g. a genuine 404 from a reachable server because the doc
 * was deleted) is returned as-is, untouched, because the server is
 * reachable and its answer -- even an error one -- is more authoritative
 * than anything cached locally.
 *
 * **M7.3's position-outbox overlay** (merging a locally queued `PUT
 * /position` write on top of whatever `Document` this function is about
 * to return, fresh OR cached -- see the plan's non-negotiable #3 and
 * `overlayOutboxOntoDocResponse`'s comment) applies at BOTH `return`
 * points below that hand back an `ok` `Document` response. The
 * reachable-server-error passthrough (no overlay -- see above) and the
 * cache/network total-miss 404 (no `Document` to overlay) are the two
 * cases it deliberately does NOT apply to. */
export async function handleDoc(request: Request, docId: string): Promise<Response> {
  const cache = await caches.open(bookCacheName(docId));
  try {
    const res = await fetchWithTimeout(request, NETWORK_TIMEOUT_MS);
    if (res.ok) {
      await cache.put(request, res.clone());
      return await overlayOutboxOntoDocResponse(res, docId); // M7.3 seam: fresh doc.
    }
    return res;
  } catch {
    const cached = await cache.match(request);
    if (cached) return await overlayOutboxOntoDocResponse(cached, docId); // M7.3 seam: cached doc.
    return jsonResponse(synthesizeDocMiss(docId));
  }
}

/** `GET /api/gpu`, `/api/jobs/{id}`, `/api/docs/{id}/synthesis`,
 * `/api/docs/{id}/audio/durations`. Nothing here is ever cached -- these
 * endpoints have no offline meaning at all. The only job is to not hang:
 * race the real fetch against `NETWORK_TIMEOUT_MS` and synthesize an
 * immediate failure if it loses (see the plan's non-negotiable #2 and
 * `routes.ts`'s `fail-fast` comment for why a bare pass-through isn't
 * good enough on a Tailscale client that's "up" with no route). */
export async function handleFailFast(request: Request): Promise<Response> {
  try {
    return await fetchWithTimeout(request, NETWORK_TIMEOUT_MS);
  } catch {
    return jsonResponse(synthesizeFailFast());
  }
}

/**
 * `fetch(request)`, but rejecting after `timeoutMs` instead of waiting
 * out however long the underlying TCP stack takes -- which, for a
 * Tailscale interface that reports "up" but has no actual route to the
 * peer, can be tens of seconds to minutes (OS-level connect-timeout
 * territory), not the sub-second failure a DNS or "connection refused"
 * error would give. `AbortController` is what makes this a REAL
 * cancellation (the in-flight request is actually torn down), not just
 * "stop waiting for a promise that's still doing work in the
 * background" -- important here because both callers (`handleDoc`,
 * `handleFailFast`) run once per poll tick, sometimes every 2s
 * (`useJobProgress`), and leaking one real network attempt per tick while
 * genuinely offline would keep opening connections forever.
 */
export async function fetchWithTimeout(request: Request, timeoutMs: number): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(request, { signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

function jsonResponse({ status, body }: { status: number; body: unknown }): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}
