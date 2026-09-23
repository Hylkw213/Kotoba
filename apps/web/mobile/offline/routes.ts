/**
 * URL -> strategy routing table -- PURE (no `fetch`/`caches`/`self`, just
 * string/URL parsing and plain data), per the M7 plan's "M7.2" and the
 * repo's pure-core + thin-shell convention (`lib/panelResize.ts`,
 * `player/needChunk.ts`). `sw.ts` is the thin shell: it turns a real
 * `FetchEvent` into a `RequestDescriptor` below, calls `classifyRequest`,
 * and executes whatever `Strategy` comes back. Keeping the *decision*
 * pure means the whole routing table -- one row per line in the plan's
 * table -- is unit-testable with plain objects, no jsdom fakery of
 * `caches`/`self` required (see `routes.test.ts`).
 *
 * Same-origin only: a cross-origin request always classifies as
 * `{ kind: "bypass" }` before anything else runs, so it can never be
 * caught by a catch-all below it (see the plan's routing table header).
 */

/** What `sw.ts`'s `fetch` handler needs from a real `Request` to route it
 * -- deliberately NOT the `Request` object itself, so this file (and its
 * tests) never touch the Fetch API at all. `sw.ts` builds this from
 * `event.request` with `{ url: request.url, method: request.method, mode:
 * request.mode, accept: request.headers.get("accept") ?? "" }`. */
export interface RequestDescriptor {
  url: string;
  method: string;
  /** `Request.mode`, e.g. `"navigate"`, `"cors"`, `"same-origin"`,
   * `"no-cors"`. Only `"navigate"` is ever branched on -- see the plan's
   * "navigations (`request.mode === "navigate"`)" row. */
  mode: string;
  /** The `Accept` request header, verbatim (may be `""` if absent). Used
   * only to detect an `EventSource`'s `text/event-stream`. */
  accept: string;
}

/** Why a request was left alone (`{ kind: "bypass" }`) -- purely
 * informational, asserted on in tests so a bypass can't quietly change
 * reason without a test noticing, but `sw.ts` treats every reason
 * identically: don't call `respondWith` at all, i.e. behave exactly as if
 * this service worker didn't exist for that request. */
export type BypassReason =
  | "cross-origin"
  | "sse"
  /** Every same-origin GET/other request that doesn't match any row in
   * the plan's table: uploads, exports, settings, engine control, `POST`/
   * `PUT`/`DELETE` of any kind, `GET /api/docs` (the bare list),
   * `GET /api/docs/trash`, etc. -- "network-only, untouched, normal
   * rejection, exactly today's behavior" per the plan's table. */
  | "uncategorized"
  /** M7.4's network-reach escape hatch -- see `NETWORK_BYPASS_PARAM`'s
   * comment for why the download manager needs one at all. Checked
   * before every other rule (same tier as cross-origin/SSE), so it works
   * uniformly for "audio" and "book-json" too, even though those two are
   * normally cache-ONLY with no network path at all. */
  | "download";

/**
 * The full decision space. Each variant maps 1:1 to a row in the plan's
 * routing table; `sw.ts` has one executor per variant. Carrying `docId`/
 * `chunkId`/`resource` here (rather than making `sw.ts` re-parse the URL)
 * keeps the regexes in exactly one place.
 */
export type Strategy =
  | { kind: "bypass"; reason: BypassReason }
  /** App shell: cache-first `index.html` from the current build's shell
   * cache. Covers every `#/doc/<id>` hash URL (see the plan's
   * "Reachability" #2) because the hash never reaches the network. */
  | { kind: "shell-navigate" }
  /** Vite's hashed `/assets/*`. Cache-first; a genuine miss falls through
   * to the network (content-hashed names make that safe to do even
   * offline-vs-stale-wise -- there's only ever one possible response body
   * for a given hashed URL). */
  | { kind: "shell-asset" }
  /** `GET /api/docs/{docId}/audio/{chunkId}.opus|.json?e=&v=&s=`.
   * Cache-first from `book-{docId}-audio`, keyed by the FULL URL
   * (including the `e`/`v`/`s` query string -- default `Cache` matching
   * already does this, so `sw.ts` just needs to pass the whole request).
   * A cache miss is answered with a synthesized 410 -- see
   * `synthesizeAudioMiss` below and the plan's non-negotiable #1. Never
   * falls through to the network, even online (see that function's
   * comment). */
  | { kind: "audio"; docId: string; chunkId: string }
  /** `GET /api/docs/{docId}` exactly (no further path segments). Network-
   * first with a short timeout (`NETWORK_TIMEOUT_MS`), falling back to
   * `book-{docId}`'s cached copy on failure/timeout, and a synthesized 404
   * if neither exists. `sw.ts`'s `handleDoc` overlays any queued position-
   * outbox row (`kind: "position"`, below) onto whichever `Document` --
   * fresh or cached -- this strategy is about to return, on BOTH paths
   * (see the plan's non-negotiable #3 and `queue.ts`'s
   * `overlayPositionOnDocument`): a doc that reaches
   * `resyncPositionFromServer` with a stale cached position, because a
   * local write is still queued, would silently rewind the book. */
  | { kind: "doc"; docId: string }
  /** `PUT /api/docs/{docId}/position` exactly -- the ONE mutating
   * endpoint this SW intercepts at all (every other mutation --
   * uploads, settings, engine control, ... -- stays `"uncategorized"`
   * bypass, exactly as today). `sw.ts`'s `handlePosition` tries the real
   * network PUT first; on failure it queues the write in the IndexedDB
   * outbox (`queue.ts`'s `enqueuePosition`, via `db.ts`) and synthesizes a
   * `200` carrying the cached `Document` shallow-patched with the new
   * position -- see the plan's non-negotiable #4. `PlayerContext.tsx`'s
   * `persistPositionNow` fires this every 5s while playing plus on pause/
   * `beforeunload`/doc-close and already swallows failures either way, so
   * the whole point of intercepting it is making sure a lost write still
   * reaches the server once reconnected (`queue.ts`'s `replayOutbox`),
   * not changing what the page ever sees. */
  | { kind: "position"; docId: string }
  /** `GET /api/docs/{docId}/text` or `/chunks`. Cache-first from
   * `book-{docId}`, cache-ONLY (no network fallback -- these only ever
   * exist because M7.4's download flow put them there). Miss -> a
   * synthesized 404 JSON. */
  | { kind: "book-json"; docId: string; resource: "text" | "chunks" }
  /** `GET /api/docs/{docId}/cover` or `/images/{name}`. Cache-first from
   * `book-{docId}`, else a genuine network fetch (no synthesized
   * fallback -- the app's existing `<img onError>` already handles a
   * missing image; see the plan's table). **Seam for M7.4**: this
   * variant intentionally does NOT write a successful network response
   * back into the cache -- populating `book-{docId}` with cover/images is
   * download.ts's job (it needs to track them for coverage accounting),
   * not an opportunistic side effect of a random `<img>` load. */
  | { kind: "book-asset"; docId: string; resource: "cover" | "image" }
  /** `GET /api/gpu`, `/api/jobs/{id}`, `/api/docs/{id}/synthesis`,
   * `/api/docs/{id}/audio/durations`. These have no offline meaning at
   * all (nothing here is ever cached), but a naive network-only pass-
   * through can hang for tens of seconds on a Tailscale client that is
   * "up" with no route to the server (see the plan's non-negotiable #2)
   * -- every caller of these polls forever and silently swallows a
   * rejection, so the fix is bounding the wait, not the retry logic.
   * `sw.ts` races the real fetch against `NETWORK_TIMEOUT_MS` and
   * synthesizes an immediate error (`synthesizeFailFast`) if it loses. */
  /** `GET /api/docs` exactly -- the library list. Network-first with a
   * cached snapshot behind it: offline the library otherwise renders
   * "No documents yet. Upload from the desktop app to get started.",
   * which is both wrong and unhelpful on a plane where the user has
   * books downloaded. Observed in a real browser with the network cut. */
  | { kind: "docs-list" }
  | { kind: "fail-fast" };

const SSE_ACCEPT = "text/event-stream";

/**
 * M7.4's network-reach escape hatch. Two of this table's routes --
 * "audio" and "book-json" (`handleAudio`/`handleBookJson` in `sw.ts`) --
 * are cache-ONLY by design (see their `Strategy` comments): a genuine
 * cache miss synthesizes a 410/404 and NEVER falls through to the
 * network, online or not. That's exactly right for playback (a
 * not-yet-downloaded chunk must fail visibly, not silently succeed with
 * nothing), but it means a naive page-initiated `fetch()` for one of
 * those URLs from the download manager (`offline/download.ts`) would
 * ALSO get the synthesized miss instead of ever reaching the server --
 * the download would "succeed" at fetching nothing, forever.
 *
 * The fix: a request carrying this query parameter is classified
 * `{ kind: "bypass", reason: "download" }` -- checked here, before ANY
 * path-pattern matching below, so it works uniformly across every route
 * in the table, not just the two that actually need it. "Bypass" means
 * exactly what it always means in this file (see the `fetch` listener in
 * `sw.ts`): this service worker does not call `respondWith` at all, so
 * the request goes straight to the real network, completely unintercepted.
 *
 * The marker is a query PARAMETER, not a header, deliberately: this
 * file's `RequestDescriptor` only carries a URL/method/mode/accept (no
 * arbitrary headers), and a query param needs no change to that shape or
 * to how `sw.ts` builds one from a real `Request` -- `new URL(req.url)`
 * already parses it. It survives the round trip to a real FastAPI server
 * unharmed too: every route this marker is ever used against declares
 * its query params individually via `Query(...)` (see
 * `apps/api/app/routers/audio.py`/`documents.py`), which silently ignores
 * an extra, undeclared parameter rather than rejecting the request.
 *
 * `markForNetworkBypass` (below) is the ONLY place that adds this marker
 * -- `download.ts` calls it when building a fetch URL, then (critically)
 * caches the response under the ORIGINAL, unmarked URL, never the marked
 * one. That's what keeps the cache key identical to what playback will
 * later request (`handleAudio`/`handleBookJson` match on the exact,
 * marker-free URL) -- see the plan's M7.4 section, "Whatever you choose,
 * the cache entry must be keyed by the exact URL that playback will
 * later request."
 */
export const NETWORK_BYPASS_PARAM = "kotoba_dl";

/** Appends `NETWORK_BYPASS_PARAM` to `url` (relative or absolute, with or
 * without an existing query string) -- pure string manipulation, no `URL`
 * object needed (so this works identically on a relative path string in
 * `download.ts`, with no base URL to supply). See `NETWORK_BYPASS_PARAM`'s
 * comment for the full picture; this is the one function that adds the
 * marker, so `classifyRequest`'s check below and every caller agree on
 * its exact spelling by construction. */
export function markForNetworkBypass(url: string): string {
  const sep = url.includes("?") ? "&" : "?";
  return `${url}${sep}${NETWORK_BYPASS_PARAM}=1`;
}

/** Matches `/api/docs/{docId}/audio/{chunkId}.opus` or `.json`. `chunkId`
 * itself is an opaque path segment as far as this router is concerned --
 * whatever characters textpipe/audio_store give it, `[^/]+` (up to the
 * LAST dot, via the two capture groups below) covers it without this file
 * needing to know its exact grammar. */
// `.webm` since M10.3: playback moved onto a media element fed by
// MediaSource, which cannot accept Ogg/Opus, so `Prefetcher` now asks
// for `.webm`. Matching it here is not cosmetic -- an unmatched audio
// request is classified `bypass`, so offline it fails as an ordinary
// network error, and `Prefetcher` treats THAT as a transient fault and
// retries silently every ~2s forever with nothing surfaced to the UI.
// Matched, it gets the synthesized 410 instead, which surfaces a real
// error and backs off. `.opus` stays matched: exports still use it and
// already-downloaded books hold it.
const AUDIO_RE = /^\/api\/docs\/([^/]+)\/audio\/([^/]+)\.(opus|webm|json)$/;
const DURATIONS_RE = /^\/api\/docs\/([^/]+)\/audio\/durations$/;
const SYNTHESIS_PROGRESS_RE = /^\/api\/docs\/([^/]+)\/synthesis$/;
const JOB_RE = /^\/api\/jobs\/([^/]+)$/;
const DOC_RE = /^\/api\/docs\/([^/]+)$/;
const POSITION_RE = /^\/api\/docs\/([^/]+)\/position$/;
const TEXT_RE = /^\/api\/docs\/([^/]+)\/text$/;
const CHUNKS_RE = /^\/api\/docs\/([^/]+)\/chunks$/;
const COVER_RE = /^\/api\/docs\/([^/]+)\/cover$/;
const IMAGE_RE = /^\/api\/docs\/([^/]+)\/images\/([^/]+)$/;

/** `GET /api/docs/{docId}` reserves two literal sub-paths that look like a
 * `docId` to `DOC_RE` but aren't one: the bare list has no `docId` segment
 * at all (so it never matches `DOC_RE` in the first place -- `/api/docs`
 * has nothing after the trailing slash), but `/api/docs/trash` DOES match
 * `DOC_RE` syntactically. It must fall through to `"uncategorized"`
 * (ordinary network-only list fetch) instead of being treated as
 * `docId === "trash"`. */
const RESERVED_DOC_PATH_SEGMENTS = new Set(["trash"]);

/**
 * The whole routing table, one `if` per row. Order matters only where
 * patterns could otherwise overlap (they don't here -- every regex above
 * is disjoint by construction), so this reads top-to-bottom exactly like
 * the plan's table.
 */
export function classifyRequest(req: RequestDescriptor, selfOrigin: string): Strategy {
  const url = new URL(req.url);

  // Rule 0, checked before anything else: same-origin only. A cross-origin
  // request (a CDN, an analytics beacon, whatever) must never be caught by
  // a catch-all further down -- see the plan's routing-table header.
  if (url.origin !== selfOrigin) return { kind: "bypass", reason: "cross-origin" };

  // M7.4's network-reach escape hatch -- see `NETWORK_BYPASS_PARAM`'s
  // comment. Checked before any path-pattern matching (including SSE/
  // navigate) so it works uniformly no matter what the URL would
  // otherwise have classified as; `download.ts` only ever actually needs
  // this for "audio"/"book-json" URLs, but nothing here assumes that.
  if (url.searchParams.has(NETWORK_BYPASS_PARAM)) return { kind: "bypass", reason: "download" };

  // SSE is never intercepted, full stop -- `respondWith` on a streaming
  // `EventSource` request is risky across engines, and no component
  // installs an `onError` handler, so letting it fail natively is already
  // silent to the UI (see the plan's "Two places I am overriding the
  // review" and non-negotiable #5). Checked before the navigate branch
  // too, though in practice a navigation never carries this header.
  if (req.accept.toLowerCase().includes(SSE_ACCEPT)) return { kind: "bypass", reason: "sse" };

  // A real browser navigation -- clicking a link, typing the URL, PWA
  // launch, reload. `#/doc/<id>` is client-side-only routing (the hash
  // never reaches the network), so EVERY navigation this app ever makes
  // is a request for the same document -- see `shellCacheName`'s cache
  // covering every book URL.
  if (req.mode === "navigate") return { kind: "shell-navigate" };

  const path = url.pathname;

  // The one exception to "everything below is GET-only" (checked here,
  // before the blanket non-GET bypass): PUT /api/docs/{docId}/position.
  // Every OTHER mutating endpoint -- uploads, settings, engine load/
  // unload, exports, priority/pause/resume, and even a POST/DELETE/PATCH
  // to this SAME position path -- still falls through to "uncategorized"
  // below untouched, exactly as today (see routes.test.ts's "mutating
  // requests" describe block).
  if (req.method === "PUT") {
    const positionMatch = POSITION_RE.exec(path);
    if (positionMatch) return { kind: "position", docId: positionMatch[1] };
  }

  // Everything below only ever applies to GET -- every other mutating
  // endpoint (`POST`/`PUT`/`DELETE`: uploads, settings, engine load/
  // unload, exports, priority/pause/resume, ...) falls straight to
  // "uncategorized" here rather than needing its own explicit exclusion
  // per route below.
  if (req.method !== "GET") return { kind: "bypass", reason: "uncategorized" };

  if (path.startsWith("/assets/")) return { kind: "shell-asset" };

  if (path === "/api/docs") return { kind: "docs-list" };

  const audioMatch = AUDIO_RE.exec(path);
  if (audioMatch) return { kind: "audio", docId: audioMatch[1], chunkId: audioMatch[2] };

  if (DURATIONS_RE.test(path)) return { kind: "fail-fast" };
  if (SYNTHESIS_PROGRESS_RE.test(path)) return { kind: "fail-fast" };
  if (path === "/api/gpu") return { kind: "fail-fast" };
  if (JOB_RE.test(path)) return { kind: "fail-fast" };

  const docMatch = DOC_RE.exec(path);
  if (docMatch && !RESERVED_DOC_PATH_SEGMENTS.has(docMatch[1])) {
    return { kind: "doc", docId: docMatch[1] };
  }

  const textMatch = TEXT_RE.exec(path);
  if (textMatch) return { kind: "book-json", docId: textMatch[1], resource: "text" };

  const chunksMatch = CHUNKS_RE.exec(path);
  if (chunksMatch) return { kind: "book-json", docId: chunksMatch[1], resource: "chunks" };

  const coverMatch = COVER_RE.exec(path);
  if (coverMatch) return { kind: "book-asset", docId: coverMatch[1], resource: "cover" };

  const imageMatch = IMAGE_RE.exec(path);
  if (imageMatch) return { kind: "book-asset", docId: imageMatch[1], resource: "image" };

  // Everything else same-origin+GET that doesn't match a row above: the
  // bare `/api/docs` list, `/api/docs/trash`, `/api/settings`, `/api/health`,
  // engine listing, preview audio, export listing, etc. -- ordinary
  // network-only, exactly today's behavior.
  return { kind: "bypass", reason: "uncategorized" };
}

/** How long `sw.ts` gives a "network-first"/"fail-fast" fetch before
 * treating it as lost and falling back/synthesizing -- see the `doc` and
 * `fail-fast` `Strategy` variants above. Chosen well under the ~tens-of-
 * seconds an unreachable-but-"up" Tailscale peer can make a bare `fetch`
 * hang for (the whole reason this timeout exists -- see the plan's non-
 * negotiable #2), and well under the shortest poller this unblocks
 * (`useJobProgress`'s 2s SSE-fallback poll) so a timed-out attempt has
 * settled well before the NEXT poll tick fires. A real, reachable server
 * answers every one of these routes in single-digit milliseconds, so this
 * is not a meaningful latency cost for the online case. */
export const NETWORK_TIMEOUT_MS = 4000;

/** Body shape for the audio-cache-miss 410 -- see the plan's non-
 * negotiable #1 and `Prefetcher.ts`'s handling (`_fetchAndDecode` reads
 * `body.error` as a string on a 410; `_markFailed` -> `onFailed` surfaces
 * it verbatim). Matches the real API's shape
 * (`_not_ready_response` in `apps/api/app/routers/audio.py`:
 * `{"status": "failed", "error": ...}` at 410) field-for-field, so
 * nothing downstream of `Prefetcher` needs to know whether a given 410
 * came from the real server or this offline synthesis. The error string
 * itself, however, deliberately does NOT reuse the server's wording
 * ("synthesis failed") -- see the comment below for why that distinction
 * matters to a future reader (namely: DO NOT "simplify" this file by
 * returning `404` here instead. `Prefetcher.ts:496-501` treats a bare
 * network error or an unexpected status as a SILENT indefinite 2s retry
 * loop with `onFailed` never firing -- the UI would sit in "loading"
 * forever with nothing shown. Only 410 routes into `_markFailed`, which
 * is what actually surfaces a visible error state.) */
export function synthesizeAudioMiss(): { status: number; body: { status: "failed"; error: string } } {
  return {
    status: 410,
    body: {
      status: "failed",
      // Distinguishable from every real-server 410 reason ("synthesis
      // failed", a G2P error, ...) so M7.5's UI can, if it wants to, tell
      // a person "this chapter isn't downloaded yet" instead of a generic
      // synthesis-failure message -- without the SW and the real API
      // needing to agree on a shared error-code vocabulary.
      error: "offline: audio chunk not downloaded",
    },
  };
}

/** Body shape for a `book-json` cache miss (`/text`, `/chunks` never
 * downloaded for this doc). `detail` matches FastAPI's default
 * `HTTPException` body shape (`{"detail": "..."}}`), which is what
 * `api/client.ts`'s `request()` already looks for when constructing its
 * `ApiError` message -- so this reads exactly like any other 404 the app
 * already knows how to show, no new error-handling path needed anywhere
 * in `src/`. */
export function synthesizeBookJsonMiss(resource: "text" | "chunks"): {
  status: number;
  body: { detail: string };
} {
  return { status: 404, body: { detail: `${resource} not downloaded for this document` } };
}

/** Body for a `doc` cache-and-network miss -- genuinely never fetched
 * this document at all while it happened to be reachable. Same
 * `{"detail": ...}` shape as `synthesizeBookJsonMiss`, for the same
 * reason. */
export function synthesizeDocMiss(docId: string): { status: number; body: { detail: string } } {
  return { status: 404, body: { detail: `document ${docId} not available offline` } };
}

/** Body for a `fail-fast` route that lost the race against
 * `NETWORK_TIMEOUT_MS`. `503` (Service Unavailable) rather than a bespoke
 * shape: every caller of these routes (`StatusBanner`, `Library`,
 * `useJobProgress`) already wraps its fetch in try/catch and silently
 * keeps the last-known value on ANY failure -- there is no special
 * handling to feed, so matching `ApiError`'s generic `{"detail": ...}`
 * shape (rather than inventing a fourth body shape in this file) is purely
 * for the polymorphism-for-free of `api/client.ts`'s `request()` already
 * knowing how to read it, should any of these ever grow one. */
export function synthesizeFailFast(): { status: number; body: { detail: string } } {
  return { status: 503, body: { detail: "offline: no route to server" } };
}
