/**
 * The download manager (M7.4): trigger synthesis, poll it, fetch and
 * verify every chunk's audio plus the book's text/chunks/cover/images,
 * and record real, re-verifiable progress. Per the repo's pure-core +
 * thin-shell convention (`lib/panelResize.ts`, `player/needChunk.ts`,
 * this folder's own `routes.ts`/`queue.ts`): chunk enumeration,
 * verification, and coverage/progress math are plain functions with no
 * `fetch`/`caches`/`indexedDB` at all (unit-tested with no browser, no
 * jsdom fakery); `downloadBook`/`getBookCoverage` below are the thin
 * shell that wires those decisions to real Cache Storage, IndexedDB and
 * `fetch` (or, in tests, hand-rolled fakes of the same three small
 * interfaces).
 *
 * ---- THE TRAP (read this before touching anything below) ----
 *
 * `sw.ts`'s `handleAudio`/`handleBookJson` are cache-ONLY: a miss
 * synthesizes a 410/404 and NEVER falls through to the network, online or
 * not (see those functions' comments in `sw.ts` and `routes.ts`'s
 * `Strategy` docs). A page-initiated `fetch()` for a not-yet-downloaded
 * chunk would therefore get the synthesized miss forever -- the download
 * would "succeed" at fetching nothing. `routes.ts`'s
 * `markForNetworkBypass`/`NETWORK_BYPASS_PARAM` is the escape hatch: a
 * request carrying that marker is classified `{kind:"bypass"}` before any
 * routing decision runs, so it reaches the real network untouched. This
 * file is the ONLY caller of `markForNetworkBypass` -- and, critically,
 * every function below that uses it caches the resulting response under
 * the CLEAN, unmarked URL (`audioUrl(...)`/plain `/text`,`/chunks` paths
 * -- exactly what `handleAudio`/`handleBookJson` will later `cache.match()`
 * against), never the marked one. Get this backwards and playback 410s
 * every "downloaded" chunk.
 *
 * `/cover` and `/images/{name}` do NOT need the marker: `handleBookAsset`
 * is cache-first-else-NETWORK (see its comment in `sw.ts`) precisely so
 * this file doesn't have to special-case them -- a plain `fetch()` already
 * reaches the server on a miss.
 *
 * ---- Ordering rules (see the plan's "Storage design") ----
 *
 * Cache FIRST, manifest SECOND, always. "Manifest says downloaded, cache
 * doesn't have it" is the harmful direction (offline playback 410s on a
 * chunk the manifest claims is ready); the reverse is a harmless re-fetch.
 * Every write path below follows: fetch -> verify -> `cache.put()` ->
 * (only then) `manifestStore.put()`.
 *
 * Coverage is computed from actual `Cache.match()`/`Cache.keys()`
 * presence, NEVER from the manifest's `chunkIdsDownloaded` alone --
 * Chrome can evict the whole origin bucket with no event this layer can
 * see. `getBookCoverage` below re-derives the downloaded set from the
 * audio cache's real keys every time it's called; the manifest is only
 * ever a resume HINT (skip re-fetching what's already there), read once
 * at the start of a `downloadBook` run to build the initial `cachedPaths`
 * set, itself always cross-checked against `audioCache.keys()` rather
 * than trusted outright (see `downloadBook`'s first steps).
 */

import type {
  Chapter,
  Chunk,
  ChunkAudioStatus,
  ChunksResponse,
  Document,
  DocumentText,
} from "../../src/api/types";
import { audioUrl, docCoverUrl, docImageUrl, PLAYBACK_AUDIO_SPEED } from "../../src/api/client";
import { markForNetworkBypass } from "./routes";
import { bookAudioCacheName, bookCacheName } from "./cacheKeys";
import { deleteManifest, getManifest, openDb, putManifest, type ManifestRecord } from "./db";

// ---------------------------------------------------------------------
// Pure core: triples, chunk selection, verification, hashing, coverage.
// No `fetch`/`caches`/`indexedDB`/`self` anywhere below this line until
// the "Thin shell" section.
// ---------------------------------------------------------------------

export interface DownloadTriple {
  engineId: string;
  voiceId: string;
  speed: number;
}

/** The `(engine, voice, speed)` a download's cache key is built for --
 * `engine`/`voice` read off the `Document` (never hardcoded); `speed` is
 * pinned to `PLAYBACK_AUDIO_SPEED`, NOT read from `doc.speed` (that was
 * the M7.4 behavior, before M8's client-side time-stretch). `api/client.ts`'s
 * `audioUrl()` -- what `chunkAudioPaths` below calls -- now always requests
 * `PLAYBACK_AUDIO_SPEED` too, so pinning it here as well, from the SAME
 * constant, is what keeps a download's cache key and a real playback
 * request from ever drifting apart: one book downloaded once plays back at
 * every speed via client-side stretch, so there is nothing left for
 * `doc.speed` to select here. `null` when the document has no engine/voice
 * chosen yet (a freshly-uploaded doc before the user has picked one) --
 * nothing to download in that case. */
export function tripleFromDocument(doc: Document): DownloadTriple | null {
  if (!doc.engine_id || !doc.voice_id) return null;
  return { engineId: doc.engine_id, voiceId: doc.voice_id, speed: PLAYBACK_AUDIO_SPEED };
}

export function triplesEqual(a: DownloadTriple | null, b: DownloadTriple | null): boolean {
  if (a === null || b === null) return a === b;
  return a.engineId === b.engineId && a.voiceId === b.voiceId && Math.abs(a.speed - b.speed) < 1e-9;
}

/** Chunk ids whose audio is actually fetchable right now for the given
 * readiness map -- "ready" (fully synthesized) or "degraded" (a fallback
 * path produced real, playable audio -- the plan is explicit: include
 * it, it plays fine). "pending"/"synthesizing"/"failed" are not
 * fetchable yet (or ever, for "failed"). */
export function downloadableChunkIds(chunks: Chunk[], readiness: Record<string, ChunkAudioStatus>): string[] {
  return chunks.filter((c) => readiness[c.id] === "ready" || readiness[c.id] === "degraded").map((c) => c.id);
}

/** The resumable delta: candidates not already present. Pure set
 * difference, split out so `downloadBook`'s loop and its tests can both
 * reason about "what's actually left to fetch" without re-deriving it
 * inline. */
export function pendingChunkIds(candidateIds: string[], alreadyPresent: ReadonlySet<string>): string[] {
  return candidateIds.filter((id) => !alreadyPresent.has(id));
}

/** Strips scheme+host, leaving `path?query` -- so a cache key built from
 * an ABSOLUTE URL (`Cache.keys()`'s `Request.url` is always absolute) can
 * be compared against one built from a RELATIVE url string (every URL
 * builder in `api/client.ts` returns relative paths). Deliberately no
 * `URL` object / `location` dependency, so this works with no base at all
 * -- see `routes.ts`'s `markForNetworkBypass` for the same reasoning. */
export function urlPathAndQuery(url: string): string {
  const schemeEnd = url.indexOf("://");
  if (schemeEnd === -1) return url;
  const pathStart = url.indexOf("/", schemeEnd + 3);
  return pathStart === -1 ? "/" : url.slice(pathStart);
}

/** The exact (clean, unmarked) opus/json URLs playback will request for
 * this chunk -- built from the SAME `audioUrl()` `api/client.ts` uses for
 * real playback requests, so there is exactly one place that can drift
 * from the wire contract. */
export function chunkAudioPaths(
  docId: string,
  chunkId: string,
  triple: DownloadTriple,
): { opus: string; json: string } {
  const settings = { e: triple.engineId, v: triple.voiceId, s: triple.speed };
  return {
    opus: audioUrl(docId, chunkId, settings, "opus"),
    json: audioUrl(docId, chunkId, settings, "json"),
  };
}

/** True iff BOTH the opus and the json sidecar for this chunk+triple are
 * present in `cachedPaths` (already normalized via `urlPathAndQuery`) --
 * a chunk with only one of the pair is not usable and must not count as
 * downloaded. */
export function chunkIsCached(
  cachedPaths: ReadonlySet<string>,
  docId: string,
  chunkId: string,
  triple: DownloadTriple,
): boolean {
  const { opus, json } = chunkAudioPaths(docId, chunkId, triple);
  return cachedPaths.has(urlPathAndQuery(opus)) && cachedPaths.has(urlPathAndQuery(json));
}

/** Normalizes a `Cache.keys()` result (an array of `Request`-likes, only
 * `.url` is ever read) into the path+query `Set` every presence check in
 * this file consumes -- one place doing the string normalization so
 * `chunkIsCached`/coverage/resume-delta callers can't disagree on it. */
export function pathSetFromCacheKeys(keys: Iterable<{ url: string }>): Set<string> {
  const out = new Set<string>();
  for (const k of keys) out.add(urlPathAndQuery(k.url));
  return out;
}

export interface VerifyResult {
  ok: boolean;
  reason?: string;
}

/** Parses the `.json` sidecar's raw text and compares its `text_hash`
 * against the chunk's CURRENT `text_hash` from the freshly-downloaded
 * `chunks.json` -- the exact staleness check the backend itself performs
 * (`apps/api/app/services/audio_store.py:259`'s `_chunk_ready`), done
 * here so a re-extraction that changed chunk boundaries between
 * synthesis and download is caught immediately, not discovered as
 * desynced highlighting offline. Also doubles as the "JSON parses" half
 * of verification the plan calls for -- a parse failure is itself a
 * verification failure, not a separate check. */
export function verifyChunkJson(rawJsonText: string, expectedTextHash: string): VerifyResult {
  let parsed: unknown;
  try {
    parsed = JSON.parse(rawJsonText);
  } catch {
    return { ok: false, reason: "sidecar JSON did not parse" };
  }
  const hash = (parsed as { text_hash?: unknown } | null)?.text_hash;
  if (typeof hash !== "string") return { ok: false, reason: "sidecar missing text_hash" };
  if (hash !== expectedTextHash) {
    return { ok: false, reason: "text_hash mismatch -- chunk boundaries changed since synthesis" };
  }
  return { ok: true };
}

/** The other half of per-chunk verification: a non-zero audio body. No
 * audio checksums -- the plan is explicit that they cost battery and
 * catch nothing this and the text_hash check don't already catch. */
export function verifyChunkOpusBytes(byteLength: number): VerifyResult {
  return byteLength > 0 ? { ok: true } : { ok: false, reason: "empty audio body" };
}

/** Tiny, deterministic, non-cryptographic (FNV-1a) hash of a string --
 * purely a change-detector, not a security or integrity primitive, so a
 * fast sync hash is the right tool (no need for `crypto.subtle`'s async
 * digest here). */
export function fnv1aHash(text: string): string {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return (h >>> 0).toString(16).padStart(8, "0");
}

/** Change-detector input for `ManifestRecord.chunksHash`: chunk BOUNDARIES
 * only (`id` + `text_hash`, in order) -- deliberately NOT the raw
 * `chunks.json` response text, which also carries the `readiness` map.
 * Readiness legitimately changes on every synthesis poll (that's the
 * whole point of polling); hashing the full response would make ordinary
 * synthesis progress look identical to a re-extraction and misfire
 * `shouldOverwriteChunksJson`'s staleness check on every single poll
 * cycle. Chunk boundaries -- which `id` exists and what `text_hash` it
 * carries -- only change on an actual re-extraction, which is the one
 * thing this hash needs to detect. */
export function chunksBoundaryHash(chunks: Chunk[]): string {
  return fnv1aHash(JSON.stringify(chunks.map((c) => [c.id, c.text_hash])));
}

/**
 * Whether it's safe to overwrite the cached `text`/`chunks` JSON with a
 * freshly-fetched copy. Per the plan's "Stale books prefer internal
 * consistency over freshness": if the book has ANY audio already
 * downloaded (verified against the OLD `chunks.json`'s chunk boundaries)
 * and the fresh `chunks.json` hashes DIFFERENTLY from what that audio was
 * verified against, overwriting would silently desync the reader's
 * highlighting/seeking against audio built for different chunk
 * boundaries -- so the answer is "no, keep serving the cached pair that
 * matches the audio on hand" (`download.ts`'s caller then sets
 * `ManifestRecord.stale = true` instead of overwriting).
 *
 * `existingHash === null` (never verified before -- nothing at stake) and
 * `existingHash === freshHash` (unchanged) are both safe to overwrite;
 * only a genuine change with audio already riding on the old boundaries
 * blocks it.
 */
export function shouldOverwriteChunksJson(
  existingHash: string | null,
  freshHash: string,
  hasDownloadedAudio: boolean,
): boolean {
  if (existingHash === null) return true;
  if (existingHash === freshHash) return true;
  return !hasDownloadedAudio;
}

export interface ChapterCoverage {
  chapterId: string;
  index: number;
  title: string;
  total: number;
  downloaded: number;
  complete: boolean;
}

/** Per-chapter chunk counts against `downloadedChunkIds` (the caller's
 * job to have derived that set from REAL cache presence -- see
 * `getBookCoverage`, below). Chapters are returned in the same order
 * they're given (callers pass `DocumentText.chapters`, already in
 * document order). A chapter with zero chunks (a heading-only chapter,
 * or one entirely made of skippable/image blocks) reports `complete:
 * true` vacuously -- there's nothing to download for it. */
export function computeChapterCoverage(
  chapters: Chapter[],
  chunks: Chunk[],
  downloadedChunkIds: ReadonlySet<string>,
): ChapterCoverage[] {
  return chapters.map((chapter) => {
    const chapterChunks = chunks.filter((c) => c.chapter_id === chapter.id);
    const downloaded = chapterChunks.filter((c) => downloadedChunkIds.has(c.id)).length;
    return {
      chapterId: chapter.id,
      index: chapter.index,
      title: chapter.title,
      total: chapterChunks.length,
      downloaded,
      complete: downloaded === chapterChunks.length,
    };
  });
}

export interface BookCoverage {
  totalChunks: number;
  downloadedChunks: number;
  /** 0..1; 1 for a book with zero chunks (vacuously fully covered --
   * mirrors the API's own `SynthesisProgressResponse.fraction` rule). */
  fraction: number;
  chapters: ChapterCoverage[];
}

export function computeBookCoverage(
  chapters: Chapter[],
  chunks: Chunk[],
  downloadedChunkIds: ReadonlySet<string>,
): BookCoverage {
  const totalChunks = chunks.length;
  const downloadedChunks = chunks.filter((c) => downloadedChunkIds.has(c.id)).length;
  return {
    totalChunks,
    downloadedChunks,
    fraction: totalChunks === 0 ? 1 : downloadedChunks / totalChunks,
    chapters: computeChapterCoverage(chapters, chunks, downloadedChunkIds),
  };
}

/** Plain-language coverage summary for the Preflight screen ("Chapters
 * 1-9 of 13") -- the plan's own example phrasing. Reports the largest
 * CONTIGUOUS prefix of fully-downloaded chapters (the common case: the
 * scheduler and this file both work through a book roughly in document
 * order) as "Chapters 1-N of TOTAL", or falls back to "K of TOTAL
 * chapters" when coverage isn't a clean prefix (e.g. priority-bumped
 * chapters, or a resumed download that picked up gaps out of order) --
 * still exact, just not expressible as a single range. */
export function describeChapterCoverage(chapters: ChapterCoverage[]): string {
  const total = chapters.length;
  if (total === 0) return "No chapters";
  let prefixComplete = 0;
  for (const c of chapters) {
    if (!c.complete) break;
    prefixComplete++;
  }
  const completeCount = chapters.filter((c) => c.complete).length;
  if (completeCount === 0) return `0 of ${total} chapters`;
  if (completeCount === total) return `All ${total} chapters`;
  if (prefixComplete === completeCount) return `Chapters 1-${prefixComplete} of ${total}`;
  return `${completeCount} of ${total} chapters`;
}

// ---------------------------------------------------------------------
// Thin shell: real Cache Storage / IndexedDB / fetch wiring. Every
// dependency is injected through a small structural interface (method
// syntax, deliberately, so a real `Cache`/`fetch` is assignable to it
// with no adapter -- see `queue.ts`'s `OutboxStore` for the same idiom)
// so tests exercise this against hand-rolled in-memory fakes, never a
// real browser.
// ---------------------------------------------------------------------

/** The subset of `Cache` this file needs. A real `caches.open(name)`
 * result satisfies this directly (method-syntax members are checked
 * bivariantly, so no adapter is needed in `DownloadButton.tsx`'s real
 * wiring). */
export interface CacheLike {
  match(url: string): Promise<Response | undefined>;
  put(url: string, response: Response): Promise<void>;
  keys(): Promise<ReadonlyArray<{ url: string }>>;
  delete(url: string): Promise<boolean>;
}

export interface ManifestStore {
  get(docId: string): Promise<ManifestRecord | undefined>;
  put(record: ManifestRecord): Promise<void>;
  delete(docId: string): Promise<void>;
}

/** Wires `ManifestStore` to a real, already-open `IDBDatabase` -- same
 * pattern as `sw.ts`'s `outboxStoreFor` for `queue.ts`'s `OutboxStore`.
 * The only place `download.ts` and `db.ts` meet. */
export function manifestStoreFromDb(db: IDBDatabase): ManifestStore {
  return {
    get: (docId) => getManifest(db, docId),
    put: (record) => putManifest(db, record),
    delete: (docId) => deleteManifest(db, docId),
  };
}

export interface DownloadDeps {
  /** A real `fetch`, or a test fake. Deliberately takes a plain `string`
   * URL (never a `Request`) -- every call site here builds its own URL
   * string, marked or not, so there's exactly one thing to get right per
   * call. */
  fetchNetwork(url: string, init?: RequestInit): Promise<Response>;
  bookCache: CacheLike;
  audioCache: CacheLike;
  manifestStore: ManifestStore;
}

/** Real-browser wiring for `DownloadDeps` -- the one place `download.ts`
 * touches `caches`/`indexedDB`/`fetch` directly. `DownloadButton.tsx`/
 * `Preflight.tsx` call this instead of duplicating the `caches.open(...)`
 * / `openDb()` plumbing; every test in `download.test.ts` bypasses it
 * entirely and builds its own in-memory fakes (`CacheLike`/`ManifestStore`
 * are real Cache/IDBDatabase-shaped, but nothing here REQUIRES the real
 * browser APIs -- see those interfaces' comments). A real `Cache`/`fetch`
 * satisfies `CacheLike`/`DownloadDeps["fetchNetwork"]` structurally, no
 * adapter needed (method-syntax members are checked bivariantly). */
export async function openDownloadDeps(docId: string): Promise<DownloadDeps> {
  const db = await openDb();
  const [bookCache, audioCache] = await Promise.all([
    caches.open(bookCacheName(docId)),
    caches.open(bookAudioCacheName(docId)),
  ]);
  return {
    fetchNetwork: (url, init) => fetch(url, init),
    bookCache,
    audioCache,
    manifestStore: manifestStoreFromDb(db),
  };
}

export interface DownloadProgress {
  phase:
    | "starting"
    | "waiting-for-synthesis"
    | "downloading"
    | "complete"
    | "paused"
    | "error"
    | "cancelled";
  chunksDownloaded: number;
  chunksTotal: number;
  bytesDownloaded: number;
  message?: string;
}

export interface DownloadOutcome {
  ok: boolean;
  state: ManifestRecord["downloadState"];
  chunksDownloaded: number;
  chunksTotal: number;
  error?: string;
}

export interface DownloadOptions {
  signal?: AbortSignal;
  onProgress?: (progress: DownloadProgress) => void;
  /** Poll cadence for `GET .../synthesis` -- the plan says "a slow
   * cadence (5-10s) is plenty"; defaults to 7s. Overridable so tests
   * don't wait for a real timer. */
  pollIntervalMs?: number;
  sleep?: (ms: number) => Promise<void>;
}

const DEFAULT_POLL_INTERVAL_MS = 7000;

/** Small worker-pool cap for concurrent chunk downloads. Each chunk is TWO
 * sequential requests (`.opus` + `.json` -- never reordered/batched within
 * a chunk, see the file comment's ordering rules), so fetching strictly
 * serially means 2x the round trips of the chunk count: a 5,000+ chunk
 * book at a plausible ~200ms/request serially is ~20 minutes and reads as
 * "stuck" to a phone user. 6 is a small, conservative pool -- enough to
 * erase most of that wall-clock cost while staying comfortably under the
 * per-origin concurrent-connection ceilings mobile browsers already
 * impose (Safari/Chrome are both around 6), so this pool's cap is the one
 * that actually governs concurrency rather than queuing invisibly behind
 * the browser's own limit, and it's gentle on the engine/API on a modest
 * connection. */
const CHUNK_FETCH_CONCURRENCY = 6;

/** Throttle for manifest persistence + progress reporting while the chunk
 * pool is running: flush whichever of "N completions" or "~500ms elapsed"
 * happens first, rather than doing one IndexedDB transaction and one
 * React re-render per chunk (significant overhead over thousands of
 * chunks on a phone). The pool's caller always does one more forced flush
 * after the whole pass finishes, so the manifest and the UI never end
 * short of the true count -- a throttle must never drop the LAST update. */
const PERSIST_EVERY_N_CHUNKS = 25;
const PERSIST_INTERVAL_MS = 500;

function defaultSleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

/** `GET /api/docs/{docId}` -- the one non-`GET .../audio|text|chunks`
 * fetch that does NOT need `markForNetworkBypass`: `"doc"` is
 * network-first-with-fallback (see `routes.ts`), so a plain fetch already
 * reaches the server and `sw.ts`'s `handleDoc` caches it as a side effect
 * of the app's normal `fetch` traffic (through the SW) -- nothing extra
 * for this file to do. */
async function fetchDocument(docId: string, deps: DownloadDeps, signal?: AbortSignal): Promise<Document> {
  const res = await deps.fetchNetwork(`/api/docs/${docId}`, { signal });
  if (!res.ok) throw new Error(`GET /api/docs/${docId} failed: ${res.status}`);
  return (await res.json()) as Document;
}

async function triggerBackgroundSynthesis(docId: string, deps: DownloadDeps, signal?: AbortSignal): Promise<void> {
  try {
    await deps.fetchNetwork(`/api/docs/${docId}/settings`, {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ background_synthesis: true }),
      signal,
    });
  } catch {
    // Best-effort -- if this is unreachable, the chunk-fetch loop below
    // will fail the same way and surface a proper "paused"/"error"
    // outcome; no need to fail the whole download just for this nudge
    // (background_synthesis may already be true from a previous run).
  }
}

interface SynthesisCounts {
  ready: number;
  degraded: number;
  pending: number;
  synthesizing: number;
  failed: number;
  total: number;
}

async function fetchSynthesisCounts(
  docId: string,
  triple: DownloadTriple,
  deps: DownloadDeps,
  signal?: AbortSignal,
): Promise<SynthesisCounts> {
  const qs = new URLSearchParams({ e: triple.engineId, v: triple.voiceId }).toString();
  const res = await deps.fetchNetwork(`/api/docs/${docId}/synthesis?${qs}`, { signal });
  if (!res.ok) throw new Error(`GET /api/docs/${docId}/synthesis failed: ${res.status}`);
  const body = (await res.json()) as {
    ready: number;
    degraded: number;
    pending: number;
    synthesizing: number;
    failed: number;
    total: number;
  };
  return body;
}

/** Fetches `/text` and `/chunks` (both marked for network bypass -- see
 * the file comment), applies `shouldOverwriteChunksJson`'s verdict, and
 * returns the DocumentText/ChunksResponse this run should treat as
 * authoritative (freshly-fetched if safe to overwrite, the still-cached
 * pair otherwise) plus whether the book is now stale. Cache writes (when
 * safe) happen before this function returns, per the cache-first rule --
 * the manifest's `stale`/`chunksHash` fields are the CALLER's job to
 * persist (it already holds the rest of the record being built). */
async function fetchAndReconcileBookJson(
  docId: string,
  deps: DownloadDeps,
  existingManifest: ManifestRecord | undefined,
  signal?: AbortSignal,
): Promise<{ text: DocumentText; chunksResponse: ChunksResponse; chunksHash: string; stale: boolean }> {
  const textUrl = `/api/docs/${docId}/text`;
  const chunksUrl = `/api/docs/${docId}/chunks`;

  const textRes = await deps.fetchNetwork(markForNetworkBypass(textUrl), { signal });
  if (!textRes.ok) throw new Error(`GET ${textUrl} failed: ${textRes.status}`);
  const textForCache = textRes.clone();
  const freshText = (await textRes.json()) as DocumentText;

  const chunksRes = await deps.fetchNetwork(markForNetworkBypass(chunksUrl), { signal });
  if (!chunksRes.ok) throw new Error(`GET ${chunksUrl} failed: ${chunksRes.status}`);
  const chunksForCache = chunksRes.clone();
  const freshChunksResponse = (await chunksRes.json()) as ChunksResponse;
  // Boundaries only -- NOT the raw response text, which also carries the
  // constantly-changing `readiness` map (see `chunksBoundaryHash`'s
  // comment). Hashing the raw text would make ordinary synthesis
  // progress look like a re-extraction on every single poll.
  const freshHash = chunksBoundaryHash(freshChunksResponse.chunks);

  const existingHash = existingManifest?.chunksHash ?? null;
  const hasDownloadedAudio = (existingManifest?.chunkIdsDownloaded.length ?? 0) > 0;
  const overwrite = shouldOverwriteChunksJson(existingHash, freshHash, hasDownloadedAudio);

  if (overwrite) {
    await deps.bookCache.put(textUrl, textForCache);
    await deps.bookCache.put(chunksUrl, chunksForCache);
    return { text: freshText, chunksResponse: freshChunksResponse, chunksHash: freshHash, stale: false };
  }

  // Fresh content differs from what the already-downloaded audio was
  // verified against -- keep serving the cached pair (matches the audio
  // on hand) and report stale, per the plan's "internal consistency over
  // freshness". Fall back to the fresh copies only if the cache
  // unexpectedly has nothing (shouldn't happen: `hasDownloadedAudio`
  // implies a previous successful cache write), so this run still has
  // *something* to work with rather than throwing.
  const cachedText = await deps.bookCache.match(textUrl);
  const cachedChunks = await deps.bookCache.match(chunksUrl);
  const text = cachedText ? ((await cachedText.json()) as DocumentText) : freshText;
  const chunksResponse = cachedChunks
    ? ((await cachedChunks.json()) as ChunksResponse)
    : freshChunksResponse;
  return { text, chunksResponse, chunksHash: existingHash ?? freshHash, stale: true };
}

/** Best-effort cover + embedded-image caching. Neither needs the network
 * bypass marker (`handleBookAsset` is cache-first-else-network already --
 * see the file comment), and neither failure is fatal to the download:
 * the reader's `<img onError>` already handles a missing cover/image, so
 * one broken image shouldn't abort an otherwise-successful book
 * download. */
async function cacheCoverAndImages(
  docId: string,
  text: DocumentText,
  deps: DownloadDeps,
  signal?: AbortSignal,
): Promise<void> {
  const coverUrl = docCoverUrl(docId);
  try {
    const res = await deps.fetchNetwork(coverUrl, { signal });
    if (res.ok) await deps.bookCache.put(coverUrl, res);
  } catch {
    // No cover, or unreachable -- not fatal, see the function comment.
  }

  const imageUrls = new Set<string>();
  for (const block of text.blocks) {
    if (block.kind !== "image") continue;
    const url = docImageUrl(docId, block.image_path);
    if (url) imageUrls.add(url);
  }
  for (const url of imageUrls) {
    try {
      const res = await deps.fetchNetwork(url, { signal });
      if (res.ok) await deps.bookCache.put(url, res);
    } catch {
      // Best-effort, see above.
    }
  }
}

/** Fetches, verifies and caches ONE chunk's audio pair. Cache writes
 * happen only after BOTH pass verification (cache-first, but only ever
 * for a chunk that's actually good) -- a failed chunk is simply left for
 * the next pass (not recorded anywhere), so it's retried automatically
 * next time `downloadBook` runs without any separate failure-tracking
 * needed. */
async function downloadAndVerifyChunk(
  docId: string,
  chunkId: string,
  triple: DownloadTriple,
  expectedTextHash: string,
  deps: DownloadDeps,
  signal?: AbortSignal,
): Promise<{ ok: true; bytes: number } | { ok: false; reason: string }> {
  const { opus: opusUrl, json: jsonUrl } = chunkAudioPaths(docId, chunkId, triple);

  const jsonRes = await deps.fetchNetwork(markForNetworkBypass(jsonUrl), { signal });
  if (!jsonRes.ok) return { ok: false, reason: `sidecar fetch failed: ${jsonRes.status}` };
  const jsonForCache = jsonRes.clone();
  const jsonText = await jsonRes.text();
  const jsonVerify = verifyChunkJson(jsonText, expectedTextHash);
  if (!jsonVerify.ok) return { ok: false, reason: jsonVerify.reason ?? "sidecar verification failed" };

  const opusRes = await deps.fetchNetwork(markForNetworkBypass(opusUrl), { signal });
  if (!opusRes.ok) return { ok: false, reason: `audio fetch failed: ${opusRes.status}` };
  const opusForCache = opusRes.clone();
  const opusBytes = await opusRes.arrayBuffer();
  const bytesVerify = verifyChunkOpusBytes(opusBytes.byteLength);
  if (!bytesVerify.ok) return { ok: false, reason: bytesVerify.reason ?? "audio verification failed" };

  // Cache FIRST -- both entries, under the clean (unmarked) URL, exactly
  // what `handleAudio` will later `cache.match()` against.
  await deps.audioCache.put(jsonUrl, jsonForCache);
  await deps.audioCache.put(opusUrl, opusForCache);

  return { ok: true, bytes: opusBytes.byteLength + jsonText.length };
}

/** Runs `downloadAndVerifyChunk` over `toFetch` with up to
 * `CHUNK_FETCH_CONCURRENCY` chunks in flight at once, via a small
 * cursor-based worker pool (each worker pulls the next index off a shared
 * counter -- no external dependency needed for this). `onChunkResult` is
 * called (and awaited) for every attempted chunk, in whatever order
 * workers actually finish; it's the caller's job to fold that into
 * `downloadedIds`/`bytesDownloaded` and to throttle persistence/reporting
 * -- this function only owns the concurrency, not the bookkeeping.
 *
 * `signal?.aborted` is checked at the top of EVERY worker loop iteration
 * (not just once up front), so an abort stops each worker from picking up
 * a NEW chunk promptly; a chunk already in flight when the signal fires
 * still runs `downloadAndVerifyChunk` to completion (that function itself
 * passes `signal` through to both `fetch` calls, so a real abort still
 * interrupts it there).
 *
 * Deliberately waits for ALL workers to settle before returning or
 * throwing -- even after one worker hits an error -- rather than racing
 * ahead the moment the first one fails. Racing ahead would let the other
 * workers' `onChunkResult` calls (which persist to the manifest) fire
 * AFTER this function's caller has already reacted to the failure (e.g.
 * `downloadBook` persisting a final "paused" manifest row), a dangling
 * write racing a return. A thrown error is only ever a single per-chunk
 * failure re-thrown after everyone's done, not a signal to abandon
 * in-flight sibling work early.
 */
async function fetchChunksPool(
  docId: string,
  toFetch: readonly string[],
  triple: DownloadTriple,
  textHashByChunkId: ReadonlyMap<string, string>,
  deps: DownloadDeps,
  signal: AbortSignal | undefined,
  onChunkResult: (
    chunkId: string,
    result: Awaited<ReturnType<typeof downloadAndVerifyChunk>>,
  ) => Promise<void> | void,
): Promise<void> {
  let cursor = 0;
  let firstError: unknown;

  async function worker(): Promise<void> {
    for (;;) {
      if (signal?.aborted) return;
      const i = cursor++;
      if (i >= toFetch.length) return;
      const chunkId = toFetch[i];
      const expectedHash = textHashByChunkId.get(chunkId);
      if (!expectedHash) continue;
      try {
        const result = await downloadAndVerifyChunk(docId, chunkId, triple, expectedHash, deps, signal);
        await onChunkResult(chunkId, result);
      } catch (err) {
        // Preserve the FIRST failure (matches the old serial loop, where
        // an unexpected throw -- as opposed to a structured `{ok: false}`
        // -- propagated out and ended the whole pass); this worker stops,
        // but siblings keep going until they exhaust the queue or notice
        // `signal.aborted` themselves.
        if (firstError === undefined) firstError = err;
        return;
      }
    }
  }

  const workerCount = Math.min(CHUNK_FETCH_CONCURRENCY, toFetch.length);
  await Promise.all(Array.from({ length: workerCount }, () => worker()));

  if (firstError !== undefined) throw firstError;
}

/**
 * Downloads (or resumes downloading) one book: ensures synthesis is
 * running, polls it, fetches+caches text/chunks/cover/images, and
 * fetches+verifies+caches every ready/degraded chunk's audio for the
 * document's own configured `(engine, voice, speed)` triple -- read off
 * the `Document`, never hardcoded. Safe to call again after a kill/sleep
 * (or a deliberate cancel): the very first thing it does is re-derive
 * "what's already cached" from the REAL audio cache's keys, so a second
 * call only ever fetches the delta -- see the file comment's "Ordering
 * rules".
 *
 * Returns once every currently-ready-or-degraded chunk is cached and the
 * server reports nothing left `pending`/`synthesizing` (`"complete"`), or
 * stops early on cancellation (`"paused"`, cache/manifest state as of the
 * last completed chunk -- nothing half-written) or a hard failure before
 * any progress could be made (`"error"`, e.g. the document has no
 * engine/voice configured yet). A transient network failure mid-loop
 * (genuinely offline) also stops with `"paused"`, not `"error"` -- the
 * next call (another explicit tap, per the plan: this is user-resumed,
 * not silently auto-retried forever) picks up the delta.
 */
export async function downloadBook(docId: string, deps: DownloadDeps, options: DownloadOptions = {}): Promise<DownloadOutcome> {
  const signal = options.signal;
  const onProgress = options.onProgress ?? (() => {});
  const pollIntervalMs = options.pollIntervalMs ?? DEFAULT_POLL_INTERVAL_MS;
  const sleep = options.sleep ?? defaultSleep;

  const report = (phase: DownloadProgress["phase"], chunksDownloaded: number, chunksTotal: number, bytesDownloaded: number, message?: string) =>
    onProgress({ phase, chunksDownloaded, chunksTotal, bytesDownloaded, message });

  try {
    report("starting", 0, 0, 0);
    if (signal?.aborted) return { ok: false, state: "paused", chunksDownloaded: 0, chunksTotal: 0, error: "cancelled" };

    const doc = await fetchDocument(docId, deps, signal);
    const triple = tripleFromDocument(doc);
    if (!triple) {
      return {
        ok: false,
        state: "error",
        chunksDownloaded: 0,
        chunksTotal: 0,
        error: "document has no engine/voice configured yet",
      };
    }

    await triggerBackgroundSynthesis(docId, deps, signal);

    const existingManifest = await deps.manifestStore.get(docId);
    let { text, chunksResponse, chunksHash, stale } = await fetchAndReconcileBookJson(
      docId,
      deps,
      existingManifest,
      signal,
    );
    await cacheCoverAndImages(docId, text, deps, signal);

    let totalChunks = chunksResponse.chunks.length;

    // Real presence, not the manifest -- see the file comment. This is
    // ALSO what makes a resumed run only fetch the delta: any chunk id
    // already in this set is skipped by `pendingChunkIds` below.
    const cachedPaths = pathSetFromCacheKeys(await deps.audioCache.keys());
    const downloadedIds = new Set(
      chunksResponse.chunks.filter((c) => chunkIsCached(cachedPaths, docId, c.id, triple)).map((c) => c.id),
    );

    // Carry forward byte accounting from a previous run of THIS SAME
    // triple only -- a different triple's bytes are a different cache
    // entirely and shouldn't inflate this run's total.
    let bytesDownloaded =
      existingManifest && triplesEqual(tripleFromManifest(existingManifest), triple)
        ? existingManifest.bytesDownloaded
        : 0;

    const persistManifest = (state: ManifestRecord["downloadState"]): Promise<void> =>
      deps.manifestStore.put({
        docId,
        engineId: triple.engineId,
        voiceId: triple.voiceId,
        speed: triple.speed,
        chunkIdsDownloaded: [...downloadedIds],
        totalChunks,
        bytesDownloaded,
        downloadState: state,
        chunksHash,
        stale,
        verifiedAt: Date.now(),
        updatedAt: Date.now(),
      });

    report("downloading", downloadedIds.size, totalChunks, bytesDownloaded);
    await persistManifest("downloading");

    let lastReadyCount = -1;
    for (;;) {
      if (signal?.aborted) {
        await persistManifest("paused");
        return { ok: false, state: "paused", chunksDownloaded: downloadedIds.size, chunksTotal: totalChunks, error: "cancelled" };
      }

      // Everything network-touching in one iteration is wrapped here (as
      // opposed to the OUTER try/catch, which only covers one-time setup
      // before the loop starts) so a transient failure mid-loop -- offline
      // partway through a long download -- still persists "paused" with
      // whatever DID complete this run, not silently leave the manifest
      // saying "downloading" forever while this function has already
      // returned. See `persistManifest`'s closure: it stays reachable
      // here because this `try` is nested INSIDE the outer one, not a
      // separate function scope.
      try {
        const counts = await fetchSynthesisCounts(docId, triple, deps, signal);
        const readyNow = counts.ready + counts.degraded;

        if (readyNow !== lastReadyCount) {
          lastReadyCount = readyNow;
          const refreshed = await fetchAndReconcileBookJson(docId, deps, await deps.manifestStore.get(docId), signal);
          // Reconciled fresh each pass -- a mid-download re-extraction
          // (rare, but possible on a long synthesis run) must flip
          // `stale`/`chunksHash` for THIS run's `persistManifest` calls,
          // not just the one computed before the loop started.
          text = refreshed.text;
          chunksResponse = refreshed.chunksResponse;
          chunksHash = refreshed.chunksHash;
          stale = refreshed.stale;
          totalChunks = chunksResponse.chunks.length;
        }

        // Recomputed every iteration, NOT only when `readyNow` just
        // changed -- for a book that's already fully synthesized,
        // `readyNow` never changes again after the first pass, but a
        // chunk that failed verification/fetch on an earlier pass is
        // still in here (it's never added to `downloadedIds`) and must
        // keep being retried. This is the fix for the retry bug: the old
        // code only ever ran the fetch block on a `readyNow` change, so a
        // fully-synthesized book got exactly one pass and any
        // first-pass failure was permanent.
        const downloadable = downloadableChunkIds(chunksResponse.chunks, chunksResponse.readiness);
        const toFetch = pendingChunkIds(downloadable, downloadedIds);

        let progressMadeThisPass = false;
        if (toFetch.length > 0) {
          const textHashByChunkId = new Map(chunksResponse.chunks.map((c) => [c.id, c.text_hash]));
          const downloadedBeforePass = downloadedIds.size;

          // Throttled persistence/reporting -- see `PERSIST_EVERY_N_CHUNKS`/
          // `PERSIST_INTERVAL_MS`'s comment. `force` guarantees the final
          // flush always happens, so the manifest/UI never end short of
          // the true count no matter how the pool's completions happened
          // to line up against the throttle windows.
          let completedSincePersist = 0;
          let lastPersistAt = Date.now();
          const maybeFlush = async (force: boolean): Promise<void> => {
            if (
              !force &&
              completedSincePersist < PERSIST_EVERY_N_CHUNKS &&
              Date.now() - lastPersistAt < PERSIST_INTERVAL_MS
            ) {
              return;
            }
            completedSincePersist = 0;
            lastPersistAt = Date.now();
            await persistManifest("downloading");
            report("downloading", downloadedIds.size, totalChunks, bytesDownloaded);
          };

          await fetchChunksPool(docId, toFetch, triple, textHashByChunkId, deps, signal, async (chunkId, result) => {
            if (result.ok) {
              downloadedIds.add(chunkId);
              bytesDownloaded += result.bytes;
            }
            // A failed verify/fetch just isn't added -- retried on a
            // later pass (this chunk id stays in `toFetch` next time
            // around, see the retry-gate fix above).
            completedSincePersist++;
            await maybeFlush(false);
          });

          await maybeFlush(true); // Guaranteed final flush.
          progressMadeThisPass = downloadedIds.size > downloadedBeforePass;
        }

        if (signal?.aborted) {
          await persistManifest("paused");
          return { ok: false, state: "paused", chunksDownloaded: downloadedIds.size, chunksTotal: totalChunks, error: "cancelled" };
        }

        const synthesisDone = counts.pending === 0 && counts.synthesizing === 0;
        const stillToDownload = pendingChunkIds(downloadable, downloadedIds).length > 0;

        if (synthesisDone && (!stillToDownload || !progressMadeThisPass)) {
          // Either everything downloadable is downloaded, or synthesis is
          // done and a full pass over the remaining chunks made no
          // progress at all -- a permanently-failing chunk (e.g. a
          // persistent verification mismatch) would otherwise spin this
          // loop forever. Stop and report honestly: `downloadBook`'s
          // caller below reports "complete" only when `stillToDownload`
          // is actually false; otherwise this is a first-class partial
          // download, not a lie about being stuck at 100%.
          break;
        }

        // Still going: either synthesis itself isn't done yet, or it is
        // but this pass made progress on a still-nonempty retry set (a
        // transient failure, not a permanent one -- see the break above).
        // Only the former is actually "waiting for synthesis".
        report(
          synthesisDone ? "downloading" : "waiting-for-synthesis",
          downloadedIds.size,
          totalChunks,
          bytesDownloaded,
        );
        await sleep(pollIntervalMs);
      } catch (err) {
        await persistManifest("paused");
        if (isAbortError(err) || signal?.aborted) {
          report("cancelled", downloadedIds.size, totalChunks, bytesDownloaded);
          return { ok: false, state: "paused", chunksDownloaded: downloadedIds.size, chunksTotal: totalChunks, error: "cancelled" };
        }
        const message = err instanceof Error ? err.message : String(err);
        report("paused", downloadedIds.size, totalChunks, bytesDownloaded, message);
        return { ok: false, state: "paused", chunksDownloaded: downloadedIds.size, chunksTotal: totalChunks, error: message };
      }
    }

    const complete = downloadedIds.size >= totalChunks;
    await persistManifest(complete ? "complete" : "downloading");
    report(complete ? "complete" : "downloading", downloadedIds.size, totalChunks, bytesDownloaded);
    return { ok: true, state: complete ? "complete" : "downloading", chunksDownloaded: downloadedIds.size, chunksTotal: totalChunks };
  } catch (err) {
    if (isAbortError(err) || signal?.aborted) {
      report("cancelled", 0, 0, 0);
      return { ok: false, state: "paused", chunksDownloaded: 0, chunksTotal: 0, error: "cancelled" };
    }
    const message = err instanceof Error ? err.message : String(err);
    report("paused", 0, 0, 0, message);
    return { ok: false, state: "paused", chunksDownloaded: 0, chunksTotal: 0, error: message };
  }
}

function tripleFromManifest(record: ManifestRecord): DownloadTriple {
  return { engineId: record.engineId, voiceId: record.voiceId, speed: record.speed };
}

/**
 * Re-derives a book's TRUE coverage from actual Cache Storage presence --
 * never from `ManifestRecord.chunkIdsDownloaded` alone (see the file
 * comment). Used by both `DownloadButton` (per-book row) and `Preflight`
 * (per-book summary line, "Chapters 1-9 of 13"). Returns `null` when
 * nothing has ever been cached for this book at all (no manifest row AND
 * no cached `chunks.json`) -- distinct from a `BookCoverage` of `{
 * fraction: 0, ... }`, which would incorrectly claim to know the book's
 * total chunk count.
 */
export interface BookCoverageResult {
  coverage: BookCoverage;
  triple: DownloadTriple;
  stale: boolean;
  /** From the manifest row directly -- this is the one place `downloadState`
   * is ground truth (it's "what phase was the last download attempt in",
   * not a presence fact `Cache.keys()` could re-derive). Everything else
   * on this result comes from real cache presence, per the file
   * comment. */
  downloadState: ManifestRecord["downloadState"];
}

export async function getBookCoverage(
  docId: string,
  deps: Pick<DownloadDeps, "bookCache" | "audioCache" | "manifestStore">,
): Promise<BookCoverageResult | null> {
  const manifest = await deps.manifestStore.get(docId);
  const cachedChunks = await deps.bookCache.match(`/api/docs/${docId}/chunks`);
  const cachedText = await deps.bookCache.match(`/api/docs/${docId}/text`);
  if (!cachedChunks || !manifest) return null;

  const chunksResponse = (await cachedChunks.json()) as ChunksResponse;
  const text = cachedText ? ((await cachedText.json()) as DocumentText) : { chapters: [] as Chapter[] };
  const triple = tripleFromManifest(manifest);

  const cachedPaths = pathSetFromCacheKeys(await deps.audioCache.keys());
  const downloadedIds = new Set(
    chunksResponse.chunks.filter((c) => chunkIsCached(cachedPaths, docId, c.id, triple)).map((c) => c.id),
  );

  return {
    coverage: computeBookCoverage(text.chapters, chunksResponse.chunks, downloadedIds),
    triple,
    stale: manifest.stale,
    downloadState: manifest.downloadState,
  };
}

/**
 * Clears a book's local download entirely -- the manifest row AND its
 * two Cache Storage entries. Not called by `downloadBook` itself (a
 * top-up run never deletes anything); this is the explicit "start over"
 * escape hatch `DownloadButton` offers for a `stale` book, since nothing
 * in the normal flow ever removes the old-boundary audio a stale
 * `chunksHash` mismatch leaves behind.
 */
export async function clearBookDownload(
  docId: string,
  deps: Pick<DownloadDeps, "bookCache" | "audioCache" | "manifestStore">,
): Promise<void> {
  for (const key of await deps.audioCache.keys()) {
    await deps.audioCache.delete(key.url);
  }
  for (const resource of [`/api/docs/${docId}/text`, `/api/docs/${docId}/chunks`, docCoverUrl(docId)]) {
    await deps.bookCache.delete(resource);
  }
  await deps.manifestStore.delete(docId);
}
