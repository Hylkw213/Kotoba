/** Keeps ~3 chunks buffered ahead of the playhead: fetches `.webm` + `.json`
 * for each and delivers them (in document order) to the caller — normally
 * `MediaElementEngine.appendChunk()`. Framework-free; network access
 * (`fetch`) is injected so tests can run with a mocked `fetch`.
 *
 * M10.3: this used to also decode (`decodeAudioData`) and, at a non-1.0x
 * rate, client-side time-stretch (`stretchBuffer`) each chunk before
 * delivery -- both are GONE. `MediaElementEngine` wants raw bytes to hand
 * `SourceBuffer.appendBuffer()`, not a decoded `AudioBuffer`, and speed is
 * now `element.playbackRate` (the browser's own stretcher) rather than a
 * hand-rolled WSOLA pass over the PCM -- see the M10 plan and
 * `MediaElementEngine.ts`'s module docstring. So `DecodedPayload.buffer` is
 * the fetched `ArrayBuffer` verbatim, `words` are the server's timings
 * completely unscaled (a word at 4.2s in the source is at 4.2s in
 * `currentTime` at every rate -- nothing to rescale), and `durationS` is
 * `meta.playback_duration_s` (the served, padded length) as-is. The name `DecodedPayload` is now a slight
 * misnomer (nothing is decoded here anymore) but is kept to avoid
 * threading a rename through every call site for a payload whose shape is
 * otherwise unchanged.
 *
 * Delivery ordering: chunks can finish fetching out of order (the network
 * doesn't respect our request order), but the caller needs them appended in
 * document order. So fetched chunks are buffered in `pendingDelivery` and
 * flushed via `_flushDeliverable()` whenever the chunk immediately
 * following the last-delivered one (skipping skipped-block chunks) becomes
 * available.
 *
 * Failure is not permanent: a 410 ("gave up", see `routers/audio.py`) can
 * mean the engine was transiently unreachable rather than a bad input —
 * the API itself re-queues such chunks once the engine is reachable again
 * (`Scheduler.reset_failed_for_engine`), so a 410'd chunk here schedules
 * its own backoff retry (`_markFailed`) and can also be revived
 * immediately via `retryFailed()` or a `chunk.ready` SSE event.
 */

import type { Chunk, ChunkAudioMeta, TimingSource, WordTiming } from "../api/types";
import { wordsInUnits } from "../lib/codePoints";

export interface PrefetcherSettingsKey {
  e: string;
  v: string;
  s: string;
}

export interface DecodedPayload {
  /** The chunk's raw `.webm` bytes, verbatim -- handed straight to
   * `MediaElementEngine.appendChunk()`'s `SourceBuffer.appendBuffer()`, no
   * decoding step in between (see the module docstring). */
  buffer: ArrayBuffer;
  words: WordTiming[];
  timingSource: TimingSource;
  durationS: number;
  degraded: boolean;
  /** The engine's seek generation (`getGeneration()`) that was live when
   * the delivery anchor was last set (the seek this delivery continues),
   * stamped at delivery time -- NOT when the fetch started (a fetch in
   * flight across a seek is still valid for the re-anchored timeline). The caller
   * threads this straight through to `MediaElementEngine.appendChunk()`'s
   * `generation` param so a delivery that arrives after the user has since
   * seeked elsewhere can be recognized as stale and dropped there instead
   * of getting appended into whatever's actually playing now (see
   * `MediaElementEngine`'s "Seek generations" docstring). `0` when no
   * `getGeneration` dep was supplied (e.g. existing tests). */
  generation: number;
}

export interface PrefetcherDeps {
  docId: string;
  settings: PrefetcherSettingsKey;
  /** All chunks in the document, in playback order. */
  chunks: Chunk[];
  /** True if this chunk's block should be skipped (skippable + the
   * matching skip_* toggle is on) — such chunks are neither fetched nor
   * counted toward the "3 ahead" window, and are skipped on delivery. */
  isChunkSkipped: (chunk: Chunk) => boolean;
  audioUrl: (docId: string, chunkId: string, settings: PrefetcherSettingsKey, ext: "webm" | "json") => string;
  /** Narrowed to `(url: string, init?: RequestInit) => Promise<Response>`
   * (rather than the full `typeof fetch` overload set) so tests can pass a
   * simple mock. `init` carries the `destroy()`-tied `AbortSignal`. */
  fetchImpl?: (url: string, init?: RequestInit) => Promise<Response>;
  onDecoded: (chunkId: string, payload: DecodedPayload) => void;
  onFailed: (chunkId: string, error: string) => void;
  postPriority: (docId: string, chunkIds: string[]) => Promise<unknown>;
  /** Start armed (fetching + requesting synthesis right away)? Defaults to
   * true. `PlayerContext` passes the current "is playback active" state
   * and then drives `arm()`/`disarm()` from playback transitions, so a
   * merely-opened document never asks the server for audio. */
  armed?: boolean;
  now?: () => number;
  setTimeoutImpl?: typeof setTimeout;
  clearTimeoutImpl?: typeof clearTimeout;
  aheadCount?: number;
  priorityCount?: number;
  coalesceWindowMs?: number;
  defaultRetryAfterS?: number;
  /** A 410 ("gave up") is not permanent from the client's point of view —
   * a synthesis outage recovers automatically once the engine comes back
   * (see `Scheduler.reset_failed_for_engine` on the API side). A failed
   * chunk is retried on its own after this many seconds (default 30),
   * doubling on each further failure up to `failedRetryCapS`. */
  failedRetryBaseS?: number;
  failedRetryCapS?: number;
  /** The chunk playback will start from — sets the initial in-order
   * delivery anchor so chunks decoded ahead of it (e.g. resuming mid-doc,
   * or opening straight into a later chapter) aren't stuck waiting for
   * chunk 0..N to "deliver" first. See `resetDeliveryAnchor`. */
  startChunkId?: string;
  /** Read once per fetch attempt (at the point the fetch actually starts,
   * not when it resolves) and stamped onto the resulting `DecodedPayload
   * .generation` -- see that field's docstring. Defaults to `() => 0`. */
  getGeneration?: () => number;
}

const DEFAULT_AHEAD = 3;
const DEFAULT_PRIORITY = 6;
const DEFAULT_COALESCE_MS = 5000;
const DEFAULT_RETRY_AFTER_S = 2;
const DEFAULT_FAILED_RETRY_BASE_S = 30;
const DEFAULT_FAILED_RETRY_CAP_S = 120;

export class Prefetcher {
  private decoded = new Set<string>();
  /** Chunks that gave up (410) and are awaiting either their backoff
   * timer (`retryTimers`, `failedRetryDelayS`) or an explicit
   * `retryFailed()`/`onChunkReadyEvent` — NOT a permanent state, see
   * `_markFailed`/`retryFailed`. */
  private failed = new Set<string>();
  private inFlight = new Set<string>();
  private pendingDelivery = new Map<string, DecodedPayload>();
  /** Pending backoff timers, keyed by chunk id — used both for a 404
   * "not ready yet" Retry-After wait and a 410 "gave up" retry-later wait
   * (never both at once for the same chunk id). */
  private retryTimers = new Map<string, ReturnType<typeof setTimeout>>();
  /** Current backoff delay (seconds) per chunk id that has failed at
   * least once — doubles on each further failure, capped at
   * `failedRetryCapS`; cleared on success or `retryFailed()`. */
  private failedRetryDelayS = new Map<string, number>();
  /** Index into `deps.chunks` (ALL chunks, document order) of the last
   * chunk delivered in order; -1 before any. Deliberately not an index
   * into the playable (non-skipped) list: the skip set can change during
   * playback (skip prefs reloading, a toggle, a failed part being left
   * out), and an index into a list that grew or shrank would point at the
   * wrong chunk -- stalling delivery for good (it waits on a chunk that was
   * already delivered) or silently dropping one. */
  private deliveredThroughIndex = -1;
  /** The engine generation current when the delivery anchor was last set
   * (`resetDeliveryAnchor` / construction). Deliveries are stamped with THIS
   * (see `_flushDeliverable`), not with the generation a fetch happened to
   * start in: in-order delivery only ever continues the timeline the last
   * seek anchored, so a fetch that began before a seek is still valid once
   * the anchor was re-set after it, whereas a delivery made after the
   * generation moved on WITHOUT a re-anchor (voice/settings change, engine
   * teardown) is stale and the engine's guard in `appendChunk` drops it. */
  private anchorGeneration = 0;
  /** Chunk ids explicitly requested via `requestChunk` (a seek/resume
   * target) that haven't been delivered yet — see `_flushDeliverable`. */
  private explicitlyRequested = new Set<string>();
  /** A skipped chunk the anchor was set at (a click on a sentence in one)
   * whose audio isn't here yet: what follows waits for it. */
  private anchoredAtSkipped: string | null = null;
  /** The chunk id most recently passed to `setPlayhead` — used by
   * `retryFailed()` to re-ensure the ahead window around wherever
   * playback actually is. */
  private lastPlayheadChunkId: string | null = null;

  private lastPriorityKey: string | null = null;
  private lastPriorityAt = 0;

  /** Aborts every in-flight `fetchImpl` call made by this instance —
   * tied to `destroy()` so a stale fetch/decode from a destroyed
   * Prefetcher (e.g. after an engine/voice/speed switch) can't complete
   * and deliver into whatever new Prefetcher replaced it. */
  private readonly abortController = new AbortController();

  private readonly fetchImpl: (url: string, init?: RequestInit) => Promise<Response>;
  private readonly now: () => number;
  private readonly setTimeoutImpl: typeof setTimeout;
  private readonly clearTimeoutImpl: typeof clearTimeout;
  private readonly aheadCount: number;
  private readonly priorityCount: number;
  private readonly coalesceWindowMs: number;
  private readonly defaultRetryAfterS: number;
  private readonly failedRetryBaseS: number;
  private readonly failedRetryCapS: number;
  private readonly getGeneration: () => number;

  private destroyed = false;
  /** While disarmed, `setPlayhead`/`requestChunk`/`onChunkReadyEvent` only
   * record what's wanted; nothing is fetched and no priority request goes
   * to the server (so no synthesis is triggered). `arm()` replays the
   * recorded playhead/explicit requests. */
  private armed: boolean;

  constructor(private deps: PrefetcherDeps) {
    // Bound to `globalThis` — these are WHATWG "unforgeable" global methods
    // (`fetch`/`setTimeout`/`clearTimeout` live on `Window`/`WorkerGlobalScope`)
    // that real browsers reject calling with any other `this` (a bare
    // reference stored as `this.fetchImpl` and invoked as `this.fetchImpl(...)`
    // passes the *Prefetcher instance* as the receiver, which throws
    // "TypeError: Illegal invocation" in real Chromium — jsdom's globals don't
    // enforce this, which is why the bug only showed up in a real browser).
    this.fetchImpl = deps.fetchImpl ?? fetch.bind(globalThis);
    this.now = deps.now ?? (() => Date.now());
    this.setTimeoutImpl = deps.setTimeoutImpl ?? setTimeout.bind(globalThis);
    this.clearTimeoutImpl = deps.clearTimeoutImpl ?? clearTimeout.bind(globalThis);
    this.aheadCount = deps.aheadCount ?? DEFAULT_AHEAD;
    this.priorityCount = deps.priorityCount ?? DEFAULT_PRIORITY;
    this.coalesceWindowMs = deps.coalesceWindowMs ?? DEFAULT_COALESCE_MS;
    this.defaultRetryAfterS = deps.defaultRetryAfterS ?? DEFAULT_RETRY_AFTER_S;
    this.failedRetryBaseS = deps.failedRetryBaseS ?? DEFAULT_FAILED_RETRY_BASE_S;
    this.failedRetryCapS = deps.failedRetryCapS ?? DEFAULT_FAILED_RETRY_CAP_S;
    this.getGeneration = deps.getGeneration ?? (() => 0);
    this.anchorGeneration = this.getGeneration();
    this.armed = deps.armed ?? true;
    if (deps.startChunkId) this.resetDeliveryAnchor(deps.startChunkId);
  }

  /** True when `chunkId` was fetched but is still held back, waiting for an
   * earlier chunk to be delivered first. The stall watchdog uses this: such
   * a chunk is invisible to the readiness map (it is marked ready only on
   * delivery), so without it a wedged in-order walk looks like "still
   * synthesizing" and is never recovered. */
  isAwaitingDelivery(chunkId: string): boolean {
    return this.pendingDelivery.has(chunkId);
  }

  isArmed(): boolean {
    return this.armed;
  }

  /** Playback started: begin fetching around the last-known playhead and
   * asking the server to synthesize ahead of it. Idempotent. */
  arm(): void {
    if (this.destroyed || this.armed) return;
    this.armed = true;
    // `disarm` dropped their timers: without this they'd never be tried again.
    this.failed.clear();
    if (this.lastPlayheadChunkId) this.setPlayhead(this.lastPlayheadChunkId);
    for (const id of this.explicitlyRequested) {
      this._ensureFetching(id);
      this._maybeSendPriority([id]);
    }
  }

  /** Playback stopped: stop asking for anything new. In-flight fetches
   * finish (their audio stays cached), pending "not ready yet"/backoff
   * timers are dropped so we don't keep polling a paused document; the
   * failed set is kept so `retryFailed()` still knows what to revive. */
  disarm(): void {
    if (!this.armed) return;
    this.armed = false;
    for (const timer of this.retryTimers.values()) this.clearTimeoutImpl(timer);
    this.retryTimers.clear();
  }

  /** Re-anchors in-order delivery at `chunkId` — call whenever the engine
   * jumps discontinuously (a seek, chapter nav, or initial position
   * restore), so chunks decoded from here on flush immediately instead of
   * waiting for now-irrelevant earlier chunks to "deliver" first. */
  resetDeliveryAnchor(chunkId: string): void {
    if (this.destroyed) return;
    const idx = this.indexOf(chunkId);
    if (idx === -1) return;
    this.anchorGeneration = this.getGeneration();
    this.anchoredAtSkipped = null;
    // A chunk already in `decoded` AND no longer sitting in
    // `pendingDelivery` was fetched, decoded, and delivered in an earlier
    // pass — its payload is gone (consumed by that delivery) and it will
    // never come through `pendingDelivery` again (nothing re-fetches an
    // already-`decoded` chunk). Anchoring *at* it (idx, not idx - 1) tells
    // `_flushDeliverable` this chunk is already handled, so it resumes
    // flushing from the chunk AFTER it instead of stalling forever waiting
    // for a payload that no longer exists (the caller is responsible for
    // redelivering `chunkId` itself from wherever it cached the decoded
    // buffer — see `PlayerContext`'s `onNeedChunk`).
    //
    // But a chunk can be `decoded` AND still sit undelivered in
    // `pendingDelivery` — e.g. it decoded while blocked behind an earlier
    // chunk that hasn't decoded yet. Anchoring *at* idx in that case would
    // make `_flushDeliverable` skip straight past it, and since nothing
    // re-fetches an already-`decoded` chunk, its payload would never be
    // delivered. Only treat it as "already handled" when it's decoded AND
    // not still pending.
    //
    // The same goes for the chunks right AFTER it: a seek back inside the
    // buffer (auto-rewind on resume, skip back) lands on a chunk whose
    // successors were handed over too and are still in the engine's buffer.
    // Anchoring at the target alone would make the walk wait on the next of
    // those forever, holding back every chunk fetched from then on (a stall
    // at the end of the buffer after every resume). So skip the whole run of
    // already-delivered chunks. After a full buffer reset this is harmless:
    // `walkOnNeedChunk` re-delivers that run from the cache itself, re-anchoring
    // at each chunk, and the first chunk it can't serve re-anchors normally.
    const all = this.deps.chunks;
    const isDelivered = (id: string) => this.decoded.has(id) && !this.pendingDelivery.has(id);
    let through = idx - 1;
    let from = idx;
    if (this.deps.isChunkSkipped(all[idx])) {
      // Delivered on its own (see `_flushDeliverable`), not by the walk: that
      // goes on after it, once it is there.
      through = idx;
      from = idx + 1;
      if (!isDelivered(chunkId)) {
        this.anchoredAtSkipped = chunkId;
        this.deliveredThroughIndex = through;
        return;
      }
    }
    for (let i = from; i < all.length; i++) {
      if (i > idx && this.deps.isChunkSkipped(all[i])) continue;
      if (!isDelivered(all[i].id)) break;
      through = i;
    }
    this.deliveredThroughIndex = through;
    this._flushDeliverable();
  }

  private indexOf(chunkId: string): number {
    return this.deps.chunks.findIndex((c) => c.id === chunkId);
  }

  /** Call whenever the playhead enters a new chunk. Ensures the next
   * `aheadCount` playable chunks (from `chunkId` inclusive) are being
   * fetched, and sends a coalesced priority request for the next
   * `priorityCount` chunk ids. */
  setPlayhead(chunkId: string): void {
    if (this.destroyed) return;
    this.lastPlayheadChunkId = chunkId;
    if (!this.armed) return;
    const startIdx = this.indexOf(chunkId);
    if (startIdx === -1) return;

    const window = this._nextPlayable(startIdx, this.aheadCount);
    for (const c of window) {
      this._ensureFetching(c.id);
    }

    const priorityIds = this._nextPlayable(startIdx, this.priorityCount).map((c) => c.id);
    if (priorityIds.length > 0) this._maybeSendPriority(priorityIds);
  }

  /** A specific chunk is needed right now (e.g. `AudioEngine.onNeedChunk`
   * from a seek) — jump the queue for it, and remember it as "explicitly
   * requested" so `_flushDeliverable` delivers it as soon as it decodes
   * even if its block is currently skipped (see that method). */
  requestChunk(chunkId: string, opts?: { force?: boolean }): void {
    if (this.destroyed) return;
    this.explicitlyRequested.add(chunkId);
    if (!this.armed) return;
    if (opts?.force && !this.decoded.has(chunkId)) {
      // Stall recovery: whatever state this chunk is stuck in (given up on,
      // backing off, a fetch that never settled), start over right now.
      const timer = this.retryTimers.get(chunkId);
      if (timer !== undefined) {
        this.clearTimeoutImpl(timer);
        this.retryTimers.delete(chunkId);
      }
      this.failed.delete(chunkId);
      this.failedRetryDelayS.delete(chunkId);
      this.inFlight.delete(chunkId);
      this._fetchAndDecode(chunkId);
      this._maybeSendPriority([chunkId]);
      return;
    }
    this._ensureFetching(chunkId);
    this._maybeSendPriority([chunkId]);
  }

  /** `chunk.ready` SSE — retry immediately instead of waiting out
   * whatever backoff is pending (a 404 Retry-After wait, or a 410
   * gave-up-for-now wait — a `chunk.ready` for this exact chunk means the
   * server has since resynthesized it, so any prior failure no longer
   * applies). */
  onChunkReadyEvent(chunkId: string): void {
    if (this.destroyed || !this.armed) return;
    const timer = this.retryTimers.get(chunkId);
    if (timer !== undefined) {
      this.clearTimeoutImpl(timer);
      this.retryTimers.delete(chunkId);
    }
    if (this.failed.delete(chunkId)) this.failedRetryDelayS.delete(chunkId);
    if (this.decoded.has(chunkId) && this.pendingDelivery.has(chunkId)) {
      // The server (re)produced this chunk's audio AFTER we fetched it but
      // BEFORE it was handed to the engine (e.g. a pronunciation-version
      // bump deleted and regenerated it while we were listening). What we
      // hold is stale -- its words/duration no longer match what the server
      // now serves -- so drop it and fetch the new files. Only safe while
      // the payload is still undelivered: the in-order anchor hasn't passed
      // it, so the refetch will flow through `_flushDeliverable` normally.
      // (A chunk already delivered stays as-is: the engine's buffer and the
      // cached words are at least consistent with each other.)
      this.pendingDelivery.delete(chunkId);
      this.decoded.delete(chunkId);
    }
    // Dedupe: a second `chunk.ready` (or one racing the refetch above) must
    // not start a parallel fetch of a chunk already being fetched -- two
    // completions would each mark it decoded / queue a delivery.
    if (!this.decoded.has(chunkId) && !this.inFlight.has(chunkId)) {
      this._fetchAndDecode(chunkId);
    }
  }

  /** Called (by `PlayerContext`, wired to `decodedChunks`' `onEvict`) when
   * the shared decoded-buffer cache drops a chunk this Prefetcher marked
   * `decoded` — e.g. an LRU eviction from seeking back across many chunks.
   * Without this, `decoded` would keep claiming the chunk is available
   * forever: `_ensureFetching`/`requestChunk` would never refetch it (they
   * bail out on `this.decoded.has(chunkId)`), and a later seek back onto it
   * would stall in `seeking` waiting for a delivery that will never come
   * (see `PlayerContext.onNeedChunk`, which calls `resetDeliveryAnchor` +
   * `requestChunk` on a cache miss — `resetDeliveryAnchor` already handles
   * re-anchoring correctly for a chunk that's no longer `decoded`, this
   * just needs to make it *not* `decoded` again). A no-op for a chunk id
   * this instance never fetched (e.g. eviction reaching a since-replaced
   * Prefetcher after a settings switch). */
  onEvicted(chunkId: string): void {
    this.decoded.delete(chunkId);
    // Defensive: an already-decoded chunk should never still be sitting in
    // `pendingDelivery` (it's removed from there the moment it's
    // delivered), but if it somehow were, delivering a payload for data
    // that's just been evicted would be wrong — refetch from scratch.
    this.pendingDelivery.delete(chunkId);
  }

  /** Not permanent: clears every currently-known-failed chunk (cancelling
   * their pending backoff timers) and re-requests audio for everything
   * around the last-known playhead — called by `PlayerContext` on a user
   * "Retry" click, when an `engine.status` event reports the doc's engine
   * became reachable again, or when a `chunk.ready` SSE event arrives (a
   * sign the engine is producing audio again, not just for that one
   * chunk). A no-op when nothing has failed. */
  retryFailed(): void {
    if (this.destroyed || !this.armed || this.failed.size === 0) return;
    const ids = Array.from(this.failed);
    this.failed.clear();
    for (const id of ids) {
      const timer = this.retryTimers.get(id);
      if (timer !== undefined) {
        this.clearTimeoutImpl(timer);
        this.retryTimers.delete(id);
      }
      this.failedRetryDelayS.delete(id);
    }
    if (this.lastPlayheadChunkId) this.setPlayhead(this.lastPlayheadChunkId);
    for (const id of ids) this._ensureFetching(id);
  }

  destroy(): void {
    this.destroyed = true;
    this.abortController.abort();
    for (const t of this.retryTimers.values()) this.clearTimeoutImpl(t);
    this.retryTimers.clear();
    this.failedRetryDelayS.clear();
    this.explicitlyRequested.clear();
  }

  private _nextPlayable(fromIndex: number, count: number): Chunk[] {
    const out: Chunk[] = [];
    for (let i = fromIndex; i < this.deps.chunks.length && out.length < count; i++) {
      const c = this.deps.chunks[i];
      if (this.deps.isChunkSkipped(c)) continue;
      out.push(c);
    }
    return out;
  }

  private _maybeSendPriority(ids: string[]): void {
    const key = ids.join(",");
    const now = this.now();
    if (key === this.lastPriorityKey && now - this.lastPriorityAt < this.coalesceWindowMs) {
      return;
    }
    this.lastPriorityKey = key;
    this.lastPriorityAt = now;
    // A hint only; fetching the audio says it when there is no connection.
    this.deps.postPriority(this.deps.docId, ids).catch(() => {});
  }

  private _ensureFetching(chunkId: string): void {
    if (this.decoded.has(chunkId) || this.failed.has(chunkId) || this.inFlight.has(chunkId)) {
      return;
    }
    if (this.retryTimers.has(chunkId)) return; // already backing off
    this._fetchAndDecode(chunkId);
  }

  private _scheduleRetry(chunkId: string, delayS: number): void {
    if (this.destroyed || !this.armed) return;
    const timer = this.setTimeoutImpl(() => {
      this.retryTimers.delete(chunkId);
      this._fetchAndDecode(chunkId);
    }, Math.max(0, delayS) * 1000);
    this.retryTimers.set(chunkId, timer);
  }

  /** A 410 ("gave up") — not permanent, see the class docstring. Reports
   * it via `onFailed` (so the UI can show an error state) but schedules
   * its own retry with a capped exponential backoff, so a transient
   * synthesis outage recovers on its own even if nothing ever calls
   * `retryFailed()` explicitly. */
  private _markFailed(chunkId: string, error: string): void {
    if (this.destroyed) return;
    this.failed.add(chunkId);
    this.deps.onFailed(chunkId, error);
    const prevDelay = this.failedRetryDelayS.get(chunkId);
    const delay = prevDelay ? Math.min(prevDelay * 2, this.failedRetryCapS) : this.failedRetryBaseS;
    this.failedRetryDelayS.set(chunkId, delay);
    if (!this.armed) return; // `arm` tries it again
    const timer = this.setTimeoutImpl(() => {
      this.retryTimers.delete(chunkId);
      this.failed.delete(chunkId);
      this._fetchAndDecode(chunkId);
    }, delay * 1000);
    this.retryTimers.set(chunkId, timer);
  }

  private async _fetchAndDecode(chunkId: string): Promise<void> {
    if (this.destroyed) return;
    if (this.decoded.has(chunkId) || this.failed.has(chunkId)) return;
    this.inFlight.add(chunkId);
    // Snapshot the generation at the moment this fetch attempt actually
    // starts (not when it resolves) -- see `DecodedPayload.generation`.
    const generation = this.getGeneration();
    try {
      const webmUrl = this.deps.audioUrl(this.deps.docId, chunkId, this.deps.settings, "webm");
      const webmRes = await this.fetchImpl(webmUrl, { signal: this.abortController.signal });
      // Re-check after every await: `destroy()` doesn't cancel this
      // in-flight `_fetchAndDecode` call (only aborts the underlying
      // fetch, which may still resolve/reject before the abort is
      // observed, e.g. a test's fake fetch, or a real fetch that raced
      // the abort) — without re-checking, a chunk fetched for a
      // since-destroyed Prefetcher (a stale engine/voice) could still
      // reach `onDecoded` and get appended into whatever new
      // Prefetcher/MediaElementEngine replaced this one.
      if (this.destroyed) return;

      if (webmRes.status === 404) {
        const retryAfterHeader = webmRes.headers.get("Retry-After");
        const retryAfterS = retryAfterHeader ? Number(retryAfterHeader) : NaN;
        this.inFlight.delete(chunkId);
        this._scheduleRetry(
          chunkId,
          Number.isFinite(retryAfterS) && retryAfterS > 0 ? retryAfterS : this.defaultRetryAfterS,
        );
        return;
      }
      if (webmRes.status === 410) {
        this.inFlight.delete(chunkId);
        let error = "synthesis failed";
        try {
          const body = await webmRes.json();
          if (this.destroyed) return;
          if (typeof body?.error === "string") error = body.error;
        } catch {
          // ignore — non-JSON body
        }
        this._markFailed(chunkId, error);
        return;
      }
      if (!webmRes.ok) {
        throw new Error(`audio fetch failed: ${webmRes.status}`);
      }

      const arrayBuffer = await webmRes.arrayBuffer();
      if (this.destroyed) return;

      const jsonUrl = this.deps.audioUrl(this.deps.docId, chunkId, this.deps.settings, "json");
      const jsonRes = await this.fetchImpl(jsonUrl, { signal: this.abortController.signal });
      if (this.destroyed) return;
      if (jsonRes.status === 404) {
        const retryAfterHeader = jsonRes.headers.get("Retry-After");
        const retryAfterS = retryAfterHeader ? Number(retryAfterHeader) : NaN;
        this.inFlight.delete(chunkId);
        this._scheduleRetry(
          chunkId,
          Number.isFinite(retryAfterS) && retryAfterS > 0 ? retryAfterS : this.defaultRetryAfterS,
        );
        return;
      }
      if (jsonRes.status === 410) {
        this.inFlight.delete(chunkId);
        this._markFailed(chunkId, "synthesis failed");
        return;
      }
      if (!jsonRes.ok) {
        throw new Error(`timings fetch failed: ${jsonRes.status}`);
      }
      const meta = (await jsonRes.json()) as ChunkAudioMeta;
      if (this.destroyed) return;

      // No decode, no stretch (M10.3) -- `arrayBuffer`/`meta.words`/
      // `meta.duration_s` are handed straight through, unmodified, to
      // whatever appends/highlights them. See the module docstring.
      this.inFlight.delete(chunkId);
      this.decoded.add(chunkId);
      this.pendingDelivery.set(chunkId, {
        buffer: arrayBuffer,
        words: wordsInUnits(meta.words ?? [], this.deps.chunks[this.indexOf(chunkId)]?.text),
        timingSource: meta.timing_source,
        // The served (padded) length, which is what the element plays and
        // what seek/clock math must lay out; words stay unpadded.
        durationS: meta.playback_duration_s ?? meta.duration_s,
        degraded: meta.degraded,
        generation,
      });
      this._flushDeliverable();
    } catch {
      if (this.destroyed) return; // e.g. the abort itself rejecting the fetch — not a real error to retry
      this.inFlight.delete(chunkId);
      // Transient network/decode error — back off and retry.
      this._scheduleRetry(chunkId, this.defaultRetryAfterS);
    }
  }

  /** Delivers decoded chunks to `onDecoded` strictly in document order
   * (skipping skipped-block chunks), so `AudioEngine.schedule()` always
   * sees them in playback order regardless of fetch completion order.
   *
   * Skipped chunks are excluded from that in-order walk entirely (they're
   * skipped by the walk below), which is correct for normal
   * progression/prefetch — but an *explicit* request (a seek/resume target
   * via `requestChunk`, tracked in `explicitlyRequested`) must still be
   * delivered once it decodes, even though its own block is currently
   * skipped: otherwise its payload sits in `pendingDelivery` forever (it's
   * never "next" in the playable walk) and the engine stalls in
   * `seeking`/`buffering`. Deliver those out-of-band, first; chunks that
   * turn out not to be skipped still flow through the ordinary in-order
   * walk below so `deliveredThroughIndex` stays consistent for whatever
   * comes after them. */
  private _flushDeliverable(): void {
    for (const chunkId of this.explicitlyRequested) {
      const chunk = this.deps.chunks.find((c) => c.id === chunkId);
      if (!chunk || !this.deps.isChunkSkipped(chunk)) continue;
      const payload = this.pendingDelivery.get(chunkId);
      if (!payload) continue;
      this.pendingDelivery.delete(chunkId);
      this.explicitlyRequested.delete(chunkId);
      if (this.anchoredAtSkipped === chunkId) this.anchoredAtSkipped = null;
      this.deps.onDecoded(chunkId, { ...payload, generation: this.anchorGeneration });
    }
    if (this.anchoredAtSkipped && this.explicitlyRequested.has(this.anchoredAtSkipped)) return;

    // Walk ALL chunks from the anchor, applying the skip set as it is NOW
    // (see `deliveredThroughIndex`).
    const all = this.deps.chunks;
    let idx = this.deliveredThroughIndex + 1;
    while (idx < all.length) {
      const chunk = all[idx];
      if (this.deps.isChunkSkipped(chunk)) {
        idx++;
        continue;
      }
      const payload = this.pendingDelivery.get(chunk.id);
      if (!payload) break;
      this.pendingDelivery.delete(chunk.id);
      this.deliveredThroughIndex = idx;
      this.explicitlyRequested.delete(chunk.id);
      this.deps.onDecoded(chunk.id, { ...payload, generation: this.anchorGeneration });
      idx++;
    }
  }
}
