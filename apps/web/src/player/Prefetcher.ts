/** Keeps ~3 chunks decoded ahead of the playhead: fetches `.opus` + `.json`
 * for each, decodes the audio, and delivers them (in document order) to
 * the caller — normally `AudioEngine.schedule()`. Framework-free; network
 * access (`fetch`) and audio decoding (`decodeAudioData`) are both
 * injected so tests can run with a mocked `fetch` and a fake decoder.
 *
 * Delivery ordering: chunks can finish fetching/decoding out of order (the
 * network doesn't respect our request order), but `AudioEngine.schedule()`
 * must be called in document order. So decoded chunks are buffered in
 * `pendingDelivery` and flushed via `_flushDeliverable()` whenever the
 * chunk immediately following the last-delivered one (skipping
 * skipped-block chunks) becomes available.
 */

import type { Chunk, ChunkAudioMeta, TimingSource, WordTiming } from "../api/types";

export interface PrefetcherSettingsKey {
  e: string;
  v: string;
  s: string;
}

export interface DecodedPayload {
  buffer: AudioBuffer;
  words: WordTiming[];
  timingSource: TimingSource;
  durationS: number;
  degraded: boolean;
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
  audioUrl: (docId: string, chunkId: string, settings: PrefetcherSettingsKey, ext: "opus" | "json") => string;
  /** Narrowed to `(url: string) => Promise<Response>` (rather than the
   * full `typeof fetch` overload set) so tests can pass a simple mock. */
  fetchImpl?: (url: string) => Promise<Response>;
  decodeAudioData: (data: ArrayBuffer) => Promise<AudioBuffer>;
  onDecoded: (chunkId: string, payload: DecodedPayload) => void;
  onFailed: (chunkId: string, error: string) => void;
  postPriority: (docId: string, chunkIds: string[]) => Promise<unknown>;
  now?: () => number;
  setTimeoutImpl?: typeof setTimeout;
  clearTimeoutImpl?: typeof clearTimeout;
  aheadCount?: number;
  priorityCount?: number;
  coalesceWindowMs?: number;
  defaultRetryAfterS?: number;
  /** The chunk playback will start from — sets the initial in-order
   * delivery anchor so chunks decoded ahead of it (e.g. resuming mid-doc,
   * or opening straight into a later chapter) aren't stuck waiting for
   * chunk 0..N to "deliver" first. See `resetDeliveryAnchor`. */
  startChunkId?: string;
}

const DEFAULT_AHEAD = 3;
const DEFAULT_PRIORITY = 6;
const DEFAULT_COALESCE_MS = 5000;
const DEFAULT_RETRY_AFTER_S = 2;

export class Prefetcher {
  private decoded = new Set<string>();
  private failed = new Set<string>();
  private inFlight = new Set<string>();
  private pendingDelivery = new Map<string, DecodedPayload>();
  private retryTimers = new Map<string, ReturnType<typeof setTimeout>>();
  private deliveredThroughIndex = -1;

  private lastPriorityKey: string | null = null;
  private lastPriorityAt = 0;

  private readonly fetchImpl: (url: string) => Promise<Response>;
  private readonly now: () => number;
  private readonly setTimeoutImpl: typeof setTimeout;
  private readonly clearTimeoutImpl: typeof clearTimeout;
  private readonly aheadCount: number;
  private readonly priorityCount: number;
  private readonly coalesceWindowMs: number;
  private readonly defaultRetryAfterS: number;

  private destroyed = false;

  constructor(private deps: PrefetcherDeps) {
    this.fetchImpl = deps.fetchImpl ?? fetch;
    this.now = deps.now ?? (() => Date.now());
    this.setTimeoutImpl = deps.setTimeoutImpl ?? setTimeout;
    this.clearTimeoutImpl = deps.clearTimeoutImpl ?? clearTimeout;
    this.aheadCount = deps.aheadCount ?? DEFAULT_AHEAD;
    this.priorityCount = deps.priorityCount ?? DEFAULT_PRIORITY;
    this.coalesceWindowMs = deps.coalesceWindowMs ?? DEFAULT_COALESCE_MS;
    this.defaultRetryAfterS = deps.defaultRetryAfterS ?? DEFAULT_RETRY_AFTER_S;
    if (deps.startChunkId) this.resetDeliveryAnchor(deps.startChunkId);
  }

  /** Re-anchors in-order delivery at `chunkId` — call whenever the engine
   * jumps discontinuously (a seek, chapter nav, or initial position
   * restore), so chunks decoded from here on flush immediately instead of
   * waiting for now-irrelevant earlier chunks to "deliver" first. */
  resetDeliveryAnchor(chunkId: string): void {
    const playable = this.orderedPlayableChunks();
    const idx = playable.findIndex((c) => c.id === chunkId);
    if (idx === -1) return;
    this.deliveredThroughIndex = idx - 1;
    this._flushDeliverable();
  }

  private orderedPlayableChunks(): Chunk[] {
    return this.deps.chunks.filter((c) => !this.deps.isChunkSkipped(c));
  }

  private indexOf(chunkId: string): number {
    return this.deps.chunks.findIndex((c) => c.id === chunkId);
  }

  /** Call whenever the playhead enters a new chunk. Ensures the next
   * `aheadCount` playable chunks (from `chunkId` inclusive) are being
   * fetched, and sends a coalesced priority request for the next
   * `priorityCount` chunk ids. */
  setPlayhead(chunkId: string): void {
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
   * from a seek) — jump the queue for it. */
  requestChunk(chunkId: string): void {
    this._ensureFetching(chunkId);
    this._maybeSendPriority([chunkId]);
  }

  /** `chunk.ready` SSE — retry immediately instead of waiting out the
   * Retry-After backoff. */
  onChunkReadyEvent(chunkId: string): void {
    const timer = this.retryTimers.get(chunkId);
    if (timer !== undefined) {
      this.clearTimeoutImpl(timer);
      this.retryTimers.delete(chunkId);
    }
    if (!this.decoded.has(chunkId) && !this.failed.has(chunkId)) {
      this._fetchAndDecode(chunkId);
    }
  }

  destroy(): void {
    this.destroyed = true;
    for (const t of this.retryTimers.values()) this.clearTimeoutImpl(t);
    this.retryTimers.clear();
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
    void this.deps.postPriority(this.deps.docId, ids);
  }

  private _ensureFetching(chunkId: string): void {
    if (this.decoded.has(chunkId) || this.failed.has(chunkId) || this.inFlight.has(chunkId)) {
      return;
    }
    if (this.retryTimers.has(chunkId)) return; // already backing off
    this._fetchAndDecode(chunkId);
  }

  private _scheduleRetry(chunkId: string, delayS: number): void {
    if (this.destroyed) return;
    const timer = this.setTimeoutImpl(() => {
      this.retryTimers.delete(chunkId);
      this._fetchAndDecode(chunkId);
    }, Math.max(0, delayS) * 1000);
    this.retryTimers.set(chunkId, timer);
  }

  private async _fetchAndDecode(chunkId: string): Promise<void> {
    if (this.decoded.has(chunkId) || this.failed.has(chunkId)) return;
    this.inFlight.add(chunkId);
    try {
      const opusUrl = this.deps.audioUrl(this.deps.docId, chunkId, this.deps.settings, "opus");
      const opusRes = await this.fetchImpl(opusUrl);

      if (opusRes.status === 404) {
        const retryAfterHeader = opusRes.headers.get("Retry-After");
        const retryAfterS = retryAfterHeader ? Number(retryAfterHeader) : NaN;
        this.inFlight.delete(chunkId);
        this._scheduleRetry(
          chunkId,
          Number.isFinite(retryAfterS) && retryAfterS > 0 ? retryAfterS : this.defaultRetryAfterS,
        );
        return;
      }
      if (opusRes.status === 410) {
        this.inFlight.delete(chunkId);
        this.failed.add(chunkId);
        let error = "synthesis failed";
        try {
          const body = await opusRes.json();
          if (typeof body?.error === "string") error = body.error;
        } catch {
          // ignore — non-JSON body
        }
        this.deps.onFailed(chunkId, error);
        return;
      }
      if (!opusRes.ok) {
        throw new Error(`audio fetch failed: ${opusRes.status}`);
      }

      const arrayBuffer = await opusRes.arrayBuffer();

      const jsonUrl = this.deps.audioUrl(this.deps.docId, chunkId, this.deps.settings, "json");
      const jsonRes = await this.fetchImpl(jsonUrl);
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
        this.failed.add(chunkId);
        this.deps.onFailed(chunkId, "synthesis failed");
        return;
      }
      if (!jsonRes.ok) {
        throw new Error(`timings fetch failed: ${jsonRes.status}`);
      }
      const meta = (await jsonRes.json()) as ChunkAudioMeta;

      const buffer = await this.deps.decodeAudioData(arrayBuffer);

      this.inFlight.delete(chunkId);
      this.decoded.add(chunkId);
      this.pendingDelivery.set(chunkId, {
        buffer,
        words: meta.words ?? [],
        timingSource: meta.timing_source,
        durationS: meta.duration_s,
        degraded: meta.degraded,
      });
      this._flushDeliverable();
    } catch {
      this.inFlight.delete(chunkId);
      // Transient network/decode error — back off and retry.
      this._scheduleRetry(chunkId, this.defaultRetryAfterS);
    }
  }

  /** Delivers decoded chunks to `onDecoded` strictly in document order
   * (skipping skipped-block chunks), so `AudioEngine.schedule()` always
   * sees them in playback order regardless of fetch completion order. */
  private _flushDeliverable(): void {
    const playable = this.orderedPlayableChunks();
    let idx = this.deliveredThroughIndex + 1;
    while (idx < playable.length) {
      const chunk = playable[idx];
      const payload = this.pendingDelivery.get(chunk.id);
      if (!payload) break;
      this.pendingDelivery.delete(chunk.id);
      this.deliveredThroughIndex = idx;
      this.deps.onDecoded(chunk.id, payload);
      idx++;
    }
  }
}
