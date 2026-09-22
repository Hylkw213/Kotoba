import { beforeEach, describe, expect, it, vi, type Mock } from "vitest";
import { Prefetcher, type DecodedPayload } from "./Prefetcher";
import type { Chunk } from "../api/types";

function makeChunk(id: string, index: number, blockId = "b1"): Chunk {
  return {
    id,
    index,
    chapter_id: "ch1",
    block_id: blockId,
    sentence_ids: [`${id}-s1`],
    char_start: index * 100,
    char_end: index * 100 + 50,
    text: "hello world",
    normalized_text: "hello world",
    text_hash: "hash",
    gap_before_ms: 0,
    is_heading: false,
  };
}

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: (k: string) => headers[k] ?? null },
    json: async () => body,
    arrayBuffer: async () => new ArrayBuffer(8),
  } as unknown as Response;
}

const audioUrl = (docId: string, chunkId: string, settings: { e: string; v: string; s: string }, ext: string) =>
  `/api/docs/${docId}/audio/${chunkId}.${ext}?e=${settings.e}&v=${settings.v}&s=${settings.s}`;

describe("Prefetcher", () => {
  let chunks: Chunk[];
  let decodedPayloads: Array<[string, DecodedPayload]>;
  let failedChunks: Array<[string, string]>;
  let priorityCalls: string[][];
  let decodeAudioData: Mock<(buf: ArrayBuffer) => Promise<AudioBuffer>>;

  beforeEach(() => {
    chunks = [makeChunk("c0", 0), makeChunk("c1", 1), makeChunk("c2", 2), makeChunk("c3", 3)];
    decodedPayloads = [];
    failedChunks = [];
    priorityCalls = [];
    decodeAudioData = vi.fn(async (_buf: ArrayBuffer) => ({ duration: 1 }) as unknown as AudioBuffer);
  });

  function makePrefetcher(overrides: Partial<ConstructorParameters<typeof Prefetcher>[0]> = {}) {
    return new Prefetcher({
      docId: "doc1",
      settings: { e: "kokoro", v: "af_heart", s: "1.0" },
      chunks,
      isChunkSkipped: () => false,
      audioUrl,
      fetchImpl: vi.fn(),
      decodeAudioData,
      onDecoded: (id, payload) => decodedPayloads.push([id, payload]),
      onFailed: (id, error) => failedChunks.push([id, error]),
      postPriority: async (_docId, ids) => {
        priorityCalls.push(ids);
      },
      setTimeoutImpl: setTimeout,
      clearTimeoutImpl: clearTimeout,
      ...overrides,
    });
  }

  it("fetches opus+json for the ahead window and decodes+delivers in order", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, {
        words: [],
        timing_source: "native",
        duration_s: 1,
        degraded: false,
      });
    });
    const p = makePrefetcher({ fetchImpl });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(3)); // aheadCount default 3

    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1", "c2"]);
    expect(priorityCalls[0]).toEqual(["c0", "c1", "c2", "c3"]); // priorityCount default 6, capped at 4 chunks
  });

  it("disarmed: records the playhead but fetches nothing and posts no priority until arm()", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, armed: false, startChunkId: "c1" });
    expect(p.isArmed()).toBe(false);
    p.setPlayhead("c1");
    p.requestChunk("c3");
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchImpl).not.toHaveBeenCalled();
    expect(priorityCalls).toEqual([]);

    // Playback starts: the recorded playhead window and the explicit
    // request are replayed.
    p.arm();
    expect(p.isArmed()).toBe(true);
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(3)); // c1, c2, c3
    expect(decodedPayloads.map(([id]) => id).sort()).toEqual(["c1", "c2", "c3"]);
    expect(priorityCalls[0]).toEqual(["c1", "c2", "c3"]);
  });

  it("disarm() drops pending not-ready retries so a paused doc isn't polled", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(404, {}, { "retry-after": "0.05" }));
    const p = makePrefetcher({ fetchImpl, aheadCount: 1, priorityCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(fetchImpl).toHaveBeenCalled());
    const callsBefore = fetchImpl.mock.calls.length;
    p.disarm();
    await new Promise((r) => setTimeout(r, 150));
    expect(fetchImpl.mock.calls.length).toBe(callsBefore);
    // Re-arming resumes from the last playhead.
    p.arm();
    await vi.waitFor(() => expect(fetchImpl.mock.calls.length).toBeGreaterThan(callsBefore));
  });

  it("delivers out-of-order decodes in document order", async () => {
    // c1 resolves before c0.
    const resolvers = new Map<string, () => void>();
    const fetchImpl = vi.fn((url: string) => {
      return new Promise<Response>((resolve) => {
        const id = url.match(/audio\/(c\d)\./)![1];
        const isOpus = url.includes(".opus");
        resolvers.set(`${id}:${isOpus ? "opus" : "json"}`, () =>
          resolve(
            isOpus
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 2 });
    p.setPlayhead("c0"); // fetches c0, c1

    // Resolve c1 fully first.
    await vi.waitFor(() => expect(resolvers.has("c1:opus")).toBe(true));
    resolvers.get("c1:opus")!();
    await vi.waitFor(() => expect(resolvers.has("c1:json")).toBe(true));
    resolvers.get("c1:json")!();
    await vi.waitFor(() => expect(decodeAudioData).toHaveBeenCalledTimes(1));
    expect(decodedPayloads).toEqual([]); // c0 hasn't arrived yet -> withheld

    await vi.waitFor(() => expect(resolvers.has("c0:opus")).toBe(true));
    resolvers.get("c0:opus")!();
    await vi.waitFor(() => expect(resolvers.has("c0:json")).toBe(true));
    resolvers.get("c0:json")!();
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(2));
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1"]); // c0 flushed before c1 despite arriving later
  });

  it("404 with Retry-After schedules a retry, then succeeds", async () => {
    vi.useFakeTimers();
    let attempt = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) {
        attempt++;
        if (attempt === 1) return jsonResponse(404, { status: "pending" }, { "Retry-After": "3" });
        return jsonResponse(200, {});
      }
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.advanceTimersByTimeAsync(0);
    expect(decodedPayloads).toEqual([]);
    expect(attempt).toBe(1);

    await vi.advanceTimersByTimeAsync(3000);
    expect(attempt).toBe(2);
    await vi.advanceTimersByTimeAsync(0);
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]);
    vi.useRealTimers();
  });

  it("chunk.ready SSE cancels the backoff and retries immediately", async () => {
    vi.useFakeTimers();
    let attempt = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) {
        attempt++;
        if (attempt === 1) return jsonResponse(404, { status: "synthesizing" }, { "Retry-After": "2" });
        return jsonResponse(200, {});
      }
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.advanceTimersByTimeAsync(0);
    expect(attempt).toBe(1);

    p.onChunkReadyEvent("c0"); // don't wait out the 2s backoff
    await vi.advanceTimersByTimeAsync(0);
    expect(attempt).toBe(2);
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]);
    vi.useRealTimers();
  });

  it("uses the default 2s Retry-After fallback when the header is missing", async () => {
    vi.useFakeTimers();
    let attempt = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) {
        attempt++;
        if (attempt === 1) return jsonResponse(404, { status: "pending" }); // no header
        return jsonResponse(200, {});
      }
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(1999);
    expect(attempt).toBe(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(attempt).toBe(2);
    vi.useRealTimers();
  });

  it("410 marks the chunk failed, notifies immediately, and does not refetch before its backoff elapses", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(410, { status: "failed", error: "hallucination guard gave up" });
      return jsonResponse(200, {});
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(failedChunks.length).toBe(1));
    expect(failedChunks[0]).toEqual(["c0", "hallucination guard gave up"]);
    expect(decodedPayloads).toEqual([]);

    // Re-requesting doesn't refetch a known-failed chunk before its own
    // backoff retry fires (see the next test) or `retryFailed()` is called.
    p.requestChunk("c0");
    await Promise.resolve();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });

  it("410 is not permanent: it retries on its own after a backoff, doubling on repeated failure", async () => {
    vi.useFakeTimers();
    let attempt = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) {
        attempt++;
        if (attempt <= 2) return jsonResponse(410, { status: "failed", error: "boom" });
        return jsonResponse(200, {});
      }
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1, failedRetryBaseS: 30, failedRetryCapS: 120 });
    p.setPlayhead("c0");
    await vi.advanceTimersByTimeAsync(0);
    expect(attempt).toBe(1);
    expect(failedChunks.length).toBe(1);

    // First backoff: 30s.
    await vi.advanceTimersByTimeAsync(29_999);
    expect(attempt).toBe(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(attempt).toBe(2);
    expect(failedChunks.length).toBe(2);

    // Second backoff doubles to 60s.
    await vi.advanceTimersByTimeAsync(59_999);
    expect(attempt).toBe(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(attempt).toBe(3);
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]);
    vi.useRealTimers();
  });

  it("retryFailed() clears failed chunks and re-fetches immediately, without waiting for the backoff", async () => {
    let attempt = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) {
        attempt++;
        if (attempt === 1) return jsonResponse(410, { status: "failed", error: "boom" });
        return jsonResponse(200, {});
      }
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(failedChunks.length).toBe(1));

    p.retryFailed();
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]));
  });

  it("retryFailed() is a no-op when nothing has failed", () => {
    const fetchImpl = vi.fn(async () => jsonResponse(200, {}));
    const p = makePrefetcher({ fetchImpl });
    expect(() => p.retryFailed()).not.toThrow();
    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("onChunkReadyEvent revives an already-failed chunk instead of ignoring it", async () => {
    // Regression: a `chunk.ready` SSE event for a chunk the Prefetcher had
    // already given up on (410) used to be silently ignored, leaving the
    // player stuck even though the server has audio ready for it now.
    let attempt = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) {
        attempt++;
        if (attempt === 1) return jsonResponse(410, { status: "failed", error: "boom" });
        return jsonResponse(200, {});
      }
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(failedChunks.length).toBe(1));

    p.onChunkReadyEvent("c0");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]));
  });

  it("coalesces identical priority requests within the coalesce window", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(200, {}));
    let now = 0;
    const p = makePrefetcher({ fetchImpl, now: () => now, coalesceWindowMs: 5000 });
    p.setPlayhead("c0");
    p.setPlayhead("c0"); // same window -> coalesced
    expect(priorityCalls.length).toBe(1);

    now = 5001;
    p.setPlayhead("c0"); // same set, but window elapsed -> sent again
    expect(priorityCalls.length).toBe(2);
  });

  it("resetDeliveryAnchor on an already-decoded chunk doesn't stall later deliveries", async () => {
    // Reproduces a real seek/resume bug: an earlier prefetch pass (e.g. a
    // chapter-nav jump) already fetched, decoded, and delivered "c0" --
    // its `pendingDelivery` payload is gone. A later seek lands back on
    // "c0" (already `decoded`, e.g. `AudioEngine.seekToChunk` cleared its
    // own `entries` and asked for it again via `onNeedChunk`), which calls
    // `resetDeliveryAnchor("c0")`. That must NOT leave the anchor waiting
    // on "c0"'s (now-nonexistent) payload forever -- "c1", fetched fresh
    // right after, must still flush normally.
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });

    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]));

    p.resetDeliveryAnchor("c0"); // re-seek into the already-decoded chunk

    p.setPlayhead("c1");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1"]));
  });

  it("resetDeliveryAnchor on a chunk that decoded but is still stuck in pendingDelivery still delivers it", async () => {
    // Reproduces the real bug: `decoded` is a permanent set, so a chunk can
    // be `decoded.has(id) === true` while its payload is STILL sitting in
    // `pendingDelivery` (blocked behind an earlier, not-yet-decoded chunk)
    // rather than already having been flushed. Anchoring *at* such a chunk
    // (the old, buggy behavior) would make `_flushDeliverable` skip right
    // over it forever, losing its payload. Set up: "cPrev" (never
    // resolves) blocks "c0" from flushing even after "c0" decodes; then
    // resetDeliveryAnchor("c0") must still result in "c0" being delivered.
    const localChunks = [
      makeChunk("cPrev", 0),
      makeChunk("c0", 1),
      makeChunk("c1", 2),
      makeChunk("c2", 3),
    ];
    const resolvers = new Map<string, () => void>();
    const fetchImpl = vi.fn((url: string) => {
      return new Promise<Response>((resolve) => {
        const id = url.match(/audio\/([^./]+)\./)![1];
        const isOpus = url.includes(".opus");
        resolvers.set(`${id}:${isOpus ? "opus" : "json"}`, () =>
          resolve(
            isOpus
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, chunks: localChunks, aheadCount: 2 });
    p.setPlayhead("cPrev"); // fetches cPrev, c0 -- cPrev deliberately never resolves

    await vi.waitFor(() => expect(resolvers.has("c0:opus")).toBe(true));
    resolvers.get("c0:opus")!();
    await vi.waitFor(() => expect(resolvers.has("c0:json")).toBe(true));
    resolvers.get("c0:json")!();
    await vi.waitFor(() => expect(decodeAudioData).toHaveBeenCalledTimes(1));
    // c0 decoded but withheld -- cPrev (index 0) hasn't decoded yet.
    expect(decodedPayloads).toEqual([]);

    p.resetDeliveryAnchor("c0"); // re-seek straight into the already-decoded-but-pending chunk

    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]); // must not be skipped/lost
  });

  it("destroy() makes public methods no-ops, preventing further fetches", async () => {
    const fetchImpl = vi.fn(async () => jsonResponse(200, {}));
    const p = makePrefetcher({ fetchImpl });
    p.destroy();

    p.setPlayhead("c0");
    p.requestChunk("c1");
    p.resetDeliveryAnchor("c0");
    p.onChunkReadyEvent("c2");
    await Promise.resolve();

    expect(fetchImpl).not.toHaveBeenCalled();
  });

  it("picks up a mid-play isChunkSkipped change without recreating the Prefetcher", async () => {
    // Mirrors the real "toggle skip footnotes mid-play" flow: `isChunkSkipped`
    // is a plain callback (PlayerContext's actual one reads a mutable ref to
    // the current `Document`), so a toggle changes what it returns on its
    // very next call -- no new Prefetcher, no re-fetch of already-decoded
    // chunks, just the next `setPlayhead()` (as the playhead advances during
    // normal playback) seeing the new value.
    const skipped = new Set<string>();
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({
      fetchImpl,
      aheadCount: 3,
      isChunkSkipped: (c) => skipped.has(c.id),
    });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1", "c2"]));

    // Toggle mid-play -- c3's block becomes skipped.
    skipped.add("c3");
    p.setPlayhead("c1"); // playhead advances, as it would during normal playback
    await Promise.resolve();

    expect(fetchImpl.mock.calls.some((c) => String(c[0]).includes("/c3."))).toBe(false);
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1", "c2"]);
  });

  it("aborts in-flight decodes on destroy so they never reach onDecoded", async () => {
    // Reproduces the stale-decode-after-settings-switch bug: a fetch that
    // was already in flight when `destroy()` is called (e.g. because the
    // user switched engine/voice/speed) must not deliver into whatever
    // replaced this Prefetcher, even if the fake fetch resolves *after*
    // destroy() runs.
    let resolveOpus: ((res: Response) => void) | null = null;
    const fetchImpl = vi.fn((url: string, init?: RequestInit) => {
      void init;
      if (url.includes(".opus")) {
        return new Promise<Response>((resolve) => {
          resolveOpus = resolve;
        });
      }
      return Promise.resolve(
        jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
      );
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(resolveOpus).not.toBeNull());

    p.destroy();

    // The stale fetch resolves anyway (network doesn't know about destroy).
    resolveOpus!(jsonResponse(200, {}));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    // Re-checking `destroyed` right after the opus fetch resolves must stop
    // the pipeline there -- the json fetch (and decode) never happen.
    expect(fetchImpl.mock.calls.some((c) => String(c[0]).includes(".json"))).toBe(false);
    expect(decodeAudioData).not.toHaveBeenCalled();
    expect(decodedPayloads).toEqual([]);

    // The abort signal handed to fetchImpl is the one destroy() aborts.
    const [, init] = fetchImpl.mock.calls[0];
    expect(init?.signal?.aborted).toBe(true);
  });

  it("requestChunk delivers an explicitly-requested chunk even while its block is currently skipped", async () => {
    // Reproduces "seeking into a sentence inside a currently-skipped block
    // stalls playback forever": c1's block is skipped, so it's excluded
    // from the normal in-order playable walk (`_flushDeliverable` would
    // never reach it) -- but an explicit `requestChunk` (as `AudioEngine`'s
    // `onNeedChunk` issues on a seek) must still be delivered.
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({
      fetchImpl,
      isChunkSkipped: (c) => c.id === "c1",
    });
    p.requestChunk("c1");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c1"]));
  });

  it("explicit request delivery doesn't disturb ordered delivery of non-skipped chunks", async () => {
    // c0 is still pending when c1 (explicitly requested, not skipped)
    // decodes -- c1 must NOT jump the queue (it should wait its turn so
    // `deliveredThroughIndex` stays consistent for c2 after it).
    const resolvers = new Map<string, () => void>();
    const fetchImpl = vi.fn((url: string) => {
      return new Promise<Response>((resolve) => {
        const id = url.match(/audio\/(c\d)\./)![1];
        const isOpus = url.includes(".opus");
        resolvers.set(`${id}:${isOpus ? "opus" : "json"}`, () =>
          resolve(
            isOpus
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 2 });
    p.setPlayhead("c0"); // fetches c0, c1
    p.requestChunk("c1"); // explicit request for c1 too (e.g. a seek onto it)

    await vi.waitFor(() => expect(resolvers.has("c1:opus")).toBe(true));
    resolvers.get("c1:opus")!();
    await vi.waitFor(() => expect(resolvers.has("c1:json")).toBe(true));
    resolvers.get("c1:json")!();
    await vi.waitFor(() => expect(decodeAudioData).toHaveBeenCalledTimes(1));
    expect(decodedPayloads).toEqual([]); // withheld -- c0 (not skipped) hasn't arrived yet

    resolvers.get("c0:opus")!();
    await vi.waitFor(() => expect(resolvers.has("c0:json")).toBe(true));
    resolvers.get("c0:json")!();
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(2));
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1"]);
  });

  it("onEvicted() makes an evicted chunk fetchable again, and it re-delivers once refetched", async () => {
    // Reproduces the seek-back-onto-an-evicted-chunk stall: once the shared
    // decoded-buffer cache (`store/audio.ts`'s `DecodedChunkCache`) drops a
    // chunk under LRU pressure, `PlayerContext` calls `onEvicted()` on the
    // active Prefetcher. Without that, `decoded.has(chunkId)` would still
    // say "yes" forever, and `requestChunk`/`_ensureFetching` would never
    // refetch it -- see the Prefetcher docstring.
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]));
    expect(fetchImpl).toHaveBeenCalledTimes(2); // opus + json for c0

    // Simulate the shared cache evicting "c0" (e.g. seeking through >N
    // chunks) and PlayerContext relaying that back to the Prefetcher.
    p.onEvicted("c0");

    // A seek back onto "c0": PlayerContext re-anchors delivery there first
    // (mirroring `onNeedChunk`), then re-requests it.
    p.resetDeliveryAnchor("c0");
    p.requestChunk("c0");
    await vi.waitFor(() => expect(fetchImpl).toHaveBeenCalledTimes(4)); // refetched opus + json

    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c0"]));
  });

  it("onEvicted() on a chunk this instance never fetched is a harmless no-op", () => {
    const p = makePrefetcher();
    expect(() => p.onEvicted("never-fetched")).not.toThrow();
  });

  it("stamps DecodedPayload.generation with getGeneration() as read when the fetch attempt starts, not when it resolves", async () => {
    // See `AudioEngine`'s "Seek generations" docstring / `DecodedPayload
    // .generation`: PlayerContext uses this to recognize (and drop) a
    // decode that was requested under an abandoned seek target by the
    // time it actually arrives.
    let generation = 5;
    const resolvers = new Map<string, () => void>();
    const fetchImpl = vi.fn((url: string) => {
      return new Promise<Response>((resolve) => {
        const isOpus = url.includes(".opus");
        resolvers.set(isOpus ? "opus" : "json", () =>
          resolve(
            isOpus
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1, getGeneration: () => generation });
    p.setPlayhead("c0"); // fetch starts now, at generation 5

    await vi.waitFor(() => expect(resolvers.has("opus")).toBe(true));
    generation = 9; // the "user seeked again" -- generation moves on before this fetch resolves
    resolvers.get("opus")!();
    await vi.waitFor(() => expect(resolvers.has("json")).toBe(true));
    resolvers.get("json")!();

    await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));
    expect(decodedPayloads[0][1].generation).toBe(5); // stamped at request time, not delivery time
  });

  it("defaults DecodedPayload.generation to 0 when no getGeneration dep is supplied", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));
    expect(decodedPayloads[0][1].generation).toBe(0);
  });

  it("does not fetch skipped chunks", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({
      fetchImpl,
      aheadCount: 3,
      isChunkSkipped: (c) => c.id === "c1",
    });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(3));
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c2", "c3"]);
    expect(fetchImpl.mock.calls.some((c) => String(c[0]).includes("/c1."))).toBe(false);
  });

  describe("M8.2: client-side speed stretch at the decode step", () => {
    it("rate !== 1: stretches the buffer via the injected dep, and scales word s/e + durationS by 1/rate -- char offsets untouched", async () => {
      const fetchImpl = vi.fn(async (url: string) => {
        if (url.includes(".opus")) return jsonResponse(200, {});
        return jsonResponse(200, {
          words: [
            { w: "hi", s: 1, e: 2, char_start: 0, char_end: 2 },
            { w: "there", s: 2, e: 4, char_start: 3, char_end: 8 },
          ],
          timing_source: "native",
          duration_s: 10,
          degraded: false,
        });
      });
      const stretchCalls: Array<[unknown, number]> = [];
      const stretchBuffer = vi.fn((buffer: AudioBuffer, rate: number) => {
        stretchCalls.push([buffer, rate]);
        return { ...(buffer as unknown as Record<string, unknown>), stretched: true } as unknown as AudioBuffer;
      });
      const p = makePrefetcher({
        fetchImpl,
        aheadCount: 1,
        settings: { e: "kokoro", v: "af_heart", s: "2.0" },
        stretchBuffer,
      });
      p.setPlayhead("c0");
      await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));

      const [, payload] = decodedPayloads[0];
      expect(stretchCalls.length).toBe(1);
      expect(stretchCalls[0][1]).toBe(2); // rate parsed from settings.s
      expect((payload.buffer as unknown as { stretched: boolean }).stretched).toBe(true);
      expect(payload.durationS).toBe(5); // 10 / 2
      expect(payload.words).toEqual([
        { w: "hi", s: 0.5, e: 1, char_start: 0, char_end: 2 }, // s/e halved
        { w: "there", s: 1, e: 2, char_start: 3, char_end: 8 }, // char offsets untouched
      ]);
    });

    it("rate === 1: stretchBuffer is never called -- zero-cost passthrough", async () => {
      const fetchImpl = vi.fn(async (url: string) => {
        if (url.includes(".opus")) return jsonResponse(200, {});
        return jsonResponse(200, {
          words: [{ w: "hi", s: 1, e: 2, char_start: 0, char_end: 2 }],
          timing_source: "native",
          duration_s: 10,
          degraded: false,
        });
      });
      const stretchBuffer = vi.fn(() => {
        throw new Error("must not be called at rate 1");
      });
      const p = makePrefetcher({
        fetchImpl,
        aheadCount: 1,
        settings: { e: "kokoro", v: "af_heart", s: "1.0" },
        stretchBuffer,
      });
      p.setPlayhead("c0");
      await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));

      expect(stretchBuffer).not.toHaveBeenCalled();
      const [, payload] = decodedPayloads[0];
      expect(payload.durationS).toBe(10);
      expect(payload.words).toEqual([{ w: "hi", s: 1, e: 2, char_start: 0, char_end: 2 }]);
    });
  });
});
