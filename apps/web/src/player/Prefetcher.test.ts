import { beforeEach, describe, expect, it, vi } from "vitest";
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

  beforeEach(() => {
    chunks = [makeChunk("c0", 0), makeChunk("c1", 1), makeChunk("c2", 2), makeChunk("c3", 3)];
    decodedPayloads = [];
    failedChunks = [];
    priorityCalls = [];
  });

  function makePrefetcher(overrides: Partial<ConstructorParameters<typeof Prefetcher>[0]> = {}) {
    return new Prefetcher({
      docId: "doc1",
      settings: { e: "kokoro", v: "af_heart", s: "1.0" },
      chunks,
      isChunkSkipped: () => false,
      audioUrl,
      fetchImpl: vi.fn(),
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

  it("fetches webm+json for the ahead window and delivers in order", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".webm")) return jsonResponse(200, {});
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
      if (url.includes(".webm")) return jsonResponse(200, {});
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

  it("delivers out-of-order fetches in document order", async () => {
    // c1 resolves before c0.
    const resolvers = new Map<string, () => void>();
    const fetchImpl = vi.fn((url: string) => {
      return new Promise<Response>((resolve) => {
        const id = url.match(/audio\/(c\d)\./)![1];
        const isWebm = url.includes(".webm");
        resolvers.set(`${id}:${isWebm ? "webm" : "json"}`, () =>
          resolve(
            isWebm
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 2 });
    p.setPlayhead("c0"); // fetches c0, c1

    // Resolve c1 fully first.
    await vi.waitFor(() => expect(resolvers.has("c1:webm")).toBe(true));
    resolvers.get("c1:webm")!();
    await vi.waitFor(() => expect(resolvers.has("c1:json")).toBe(true));
    resolvers.get("c1:json")!();
    await vi.waitFor(() => expect(resolvers.has("c0:webm")).toBe(true)); // c0's fetch already started too
    expect(decodedPayloads).toEqual([]); // c0 hasn't arrived yet -> withheld

    resolvers.get("c0:webm")!();
    await vi.waitFor(() => expect(resolvers.has("c0:json")).toBe(true));
    resolvers.get("c0:json")!();
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(2));
    expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1"]); // c0 flushed before c1 despite arriving later
  });

  it("404 with Retry-After schedules a retry, then succeeds", async () => {
    vi.useFakeTimers();
    let attempt = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".webm")) {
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
      if (url.includes(".webm")) {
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
      if (url.includes(".webm")) {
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
      if (url.includes(".webm")) return jsonResponse(410, { status: "failed", error: "hallucination guard gave up" });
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
      if (url.includes(".webm")) {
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
      if (url.includes(".webm")) {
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

  it("a part that failed is tried again after a pause", async () => {
    let gone = true;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes("c0.webm") && gone) return jsonResponse(410, { error: "engine down" });
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(failedChunks.length).toBe(1));
    p.disarm();
    gone = false;
    p.arm();
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1", "c2"]));
  });

  it("goes on after a skipped part that was asked for, in order", async () => {
    chunks.push(makeChunk("c4", 4), makeChunk("c5", 5));
    let release = () => {};
    const slow = new Promise<void>((r) => (release = r));
    let generation = 0;
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes("c3.webm")) await slow;
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, startChunkId: "c0", isChunkSkipped: (c) => c.id === "c3", getGeneration: () => generation });
    // A click on a sentence in the skipped part: what the player does.
    p.resetDeliveryAnchor("c3");
    generation = 1;
    p.resetDeliveryAnchor("c3");
    p.requestChunk("c3");
    p.setPlayhead("c3");
    await vi.waitFor(() => expect(p.isAwaitingDelivery("c5")).toBe(true));
    expect(decodedPayloads).toEqual([]); // nothing before the part itself
    release();
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c3", "c4", "c5"]));
    expect(decodedPayloads.map(([, d]) => d.generation)).toEqual([1, 1, 1]);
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
      if (url.includes(".webm")) {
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

  it("chunk.ready for a chunk fetched earlier but not yet delivered refetches the regenerated audio", async () => {
    // c1 finishes while c0 is still missing, so c1 sits undelivered in
    // pendingDelivery. The server then regenerates c1 (new duration).
    let c1Duration = 10;
    let c0Gate: (() => void) | null = null;
    const c0Held = new Promise<void>((r) => (c0Gate = r));
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes("c0.webm")) await c0Held;
      if (url.includes(".webm")) return jsonResponse(200, {});
      const dur = url.includes("c1.json") ? c1Duration : 1;
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: dur, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 2 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(fetchImpl.mock.calls.filter(([u]) => String(u).includes("c1.json")).length).toBe(1));
    c1Duration = 25;
    p.onChunkReadyEvent("c1");
    await vi.waitFor(() => expect(fetchImpl.mock.calls.filter(([u]) => String(u).includes("c1.json")).length).toBe(2));
    c0Gate!();
    await vi.waitFor(() => expect(decodedPayloads.length).toBeGreaterThanOrEqual(2));
    const c1 = decodedPayloads.filter(([id]) => id === "c1");
    expect(c1[c1.length - 1][1].durationS).toBe(25);
  });

  it("requestChunk({force}) revives a chunk stuck in the failed/backoff state immediately", async () => {
    let c0Ok = false;
    const fetchImpl = vi.fn(async (url: string) => {
      if (!c0Ok) return jsonResponse(410, { error: "boom" });
      if (url.includes(".webm")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(failedChunks.length).toBe(1)); // now backing off for 30s
    c0Ok = true;
    p.requestChunk("c0"); // plain request respects the backoff
    await new Promise((r) => setTimeout(r, 20));
    expect(decodedPayloads.length).toBe(0);
    p.requestChunk("c0", { force: true });
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]));
  });

  it("a chunk that 404s (not ready) is delivered once its chunk.ready arrives, without waiting for the Retry-After", async () => {
    let ready = false;
    const fetchImpl = vi.fn(async (url: string) => {
      if (!ready) return jsonResponse(404, { status: "synthesizing" }, { "Retry-After": "600" });
      if (url.includes(".webm")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(fetchImpl).toHaveBeenCalledTimes(1));
    await new Promise((r) => setTimeout(r, 10));
    ready = true;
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

  it("resetDeliveryAnchor on an already-fetched chunk doesn't stall later deliveries", async () => {
    // Reproduces a real seek/resume bug: an earlier prefetch pass (e.g. a
    // chapter-nav jump) already fetched and delivered "c0" -- its
    // `pendingDelivery` payload is gone. A later seek lands back on "c0"
    // (already `decoded`, e.g. `MediaElementEngine.seekToChunk` cleared its
    // own bookkeeping and asked for it again via `onNeedChunk`), which
    // calls `resetDeliveryAnchor("c0")`. That must NOT leave the anchor
    // waiting on "c0"'s (now-nonexistent) payload forever -- "c1", fetched
    // fresh right after, must still flush normally.
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".webm")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });

    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]));

    p.resetDeliveryAnchor("c0"); // re-seek into the already-fetched chunk

    p.setPlayhead("c1");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1"]));
  });

  it("resetDeliveryAnchor on a chunk that fetched but is still stuck in pendingDelivery still delivers it", async () => {
    // Reproduces the real bug: `decoded` is a permanent set, so a chunk can
    // be `decoded.has(id) === true` while its payload is STILL sitting in
    // `pendingDelivery` (blocked behind an earlier, not-yet-fetched chunk)
    // rather than already having been flushed. Anchoring *at* such a chunk
    // (the old, buggy behavior) would make `_flushDeliverable` skip right
    // over it forever, losing its payload. Set up: "cPrev" (never
    // resolves) blocks "c0" from flushing even after "c0" fetches; then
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
        const isWebm = url.includes(".webm");
        resolvers.set(`${id}:${isWebm ? "webm" : "json"}`, () =>
          resolve(
            isWebm
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, chunks: localChunks, aheadCount: 2 });
    p.setPlayhead("cPrev"); // fetches cPrev, c0 -- cPrev deliberately never resolves

    await vi.waitFor(() => expect(resolvers.has("c0:webm")).toBe(true));
    resolvers.get("c0:webm")!();
    await vi.waitFor(() => expect(resolvers.has("c0:json")).toBe(true));
    resolvers.get("c0:json")!();
    await new Promise((r) => setTimeout(r, 0)); // flush the fetch/json-parse microtask chain
    expect(decodedPayloads).toEqual([]); // c0 fetched but withheld -- cPrev (index 0) hasn't yet

    p.resetDeliveryAnchor("c0"); // re-seek straight into the already-fetched-but-pending chunk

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
    // very next call -- no new Prefetcher, no re-fetch of already-fetched
    // chunks, just the next `setPlayhead()` (as the playhead advances during
    // normal playback) seeing the new value.
    const skipped = new Set<string>();
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".webm")) return jsonResponse(200, {});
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

  it("aborts in-flight fetches on destroy so they never reach onDecoded", async () => {
    // Reproduces the stale-fetch-after-settings-switch bug: a fetch that
    // was already in flight when `destroy()` is called (e.g. because the
    // user switched engine/voice) must not deliver into whatever replaced
    // this Prefetcher, even if the fake fetch resolves *after* destroy()
    // runs.
    let resolveWebm: ((res: Response) => void) | null = null;
    const fetchImpl = vi.fn((url: string, init?: RequestInit) => {
      void init;
      if (url.includes(".webm")) {
        return new Promise<Response>((resolve) => {
          resolveWebm = resolve;
        });
      }
      return Promise.resolve(
        jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
      );
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(resolveWebm).not.toBeNull());

    p.destroy();

    // The stale fetch resolves anyway (network doesn't know about destroy).
    resolveWebm!(jsonResponse(200, {}));
    await Promise.resolve();
    await Promise.resolve();
    await Promise.resolve();

    // Re-checking `destroyed` right after the webm fetch resolves must stop
    // the pipeline there -- the json fetch never happens.
    expect(fetchImpl.mock.calls.some((c) => String(c[0]).includes(".json"))).toBe(false);
    expect(decodedPayloads).toEqual([]);

    // The abort signal handed to fetchImpl is the one destroy() aborts.
    const [, init] = fetchImpl.mock.calls[0];
    expect(init?.signal?.aborted).toBe(true);
  });

  it("requestChunk delivers an explicitly-requested chunk even while its block is currently skipped", async () => {
    // Reproduces "seeking into a sentence inside a currently-skipped block
    // stalls playback forever": c1's block is skipped, so it's excluded
    // from the normal in-order playable walk (`_flushDeliverable` would
    // never reach it) -- but an explicit `requestChunk` (as
    // `MediaElementEngine`'s `onNeedChunk` issues on a seek) must still be
    // delivered.
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".webm")) return jsonResponse(200, {});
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
    // fetches -- c1 must NOT jump the queue (it should wait its turn so
    // `deliveredThroughIndex` stays consistent for c2 after it).
    const resolvers = new Map<string, () => void>();
    const fetchImpl = vi.fn((url: string) => {
      return new Promise<Response>((resolve) => {
        const id = url.match(/audio\/(c\d)\./)![1];
        const isWebm = url.includes(".webm");
        resolvers.set(`${id}:${isWebm ? "webm" : "json"}`, () =>
          resolve(
            isWebm
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 2 });
    p.setPlayhead("c0"); // fetches c0, c1
    p.requestChunk("c1"); // explicit request for c1 too (e.g. a seek onto it)

    await vi.waitFor(() => expect(resolvers.has("c1:webm")).toBe(true));
    resolvers.get("c1:webm")!();
    await vi.waitFor(() => expect(resolvers.has("c1:json")).toBe(true));
    resolvers.get("c1:json")!();
    await vi.waitFor(() => expect(resolvers.has("c0:webm")).toBe(true));
    expect(decodedPayloads).toEqual([]); // withheld -- c0 (not skipped) hasn't arrived yet

    resolvers.get("c0:webm")!();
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
      if (url.includes(".webm")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0"]));
    expect(fetchImpl).toHaveBeenCalledTimes(2); // webm + json for c0

    // Simulate the shared cache evicting "c0" (e.g. seeking through >N
    // chunks) and PlayerContext relaying that back to the Prefetcher.
    p.onEvicted("c0");

    // A seek back onto "c0": PlayerContext re-anchors delivery there first
    // (mirroring `onNeedChunk`), then re-requests it.
    p.resetDeliveryAnchor("c0");
    p.requestChunk("c0");
    await vi.waitFor(() => expect(fetchImpl).toHaveBeenCalledTimes(4)); // refetched webm + json

    await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c0"]));
  });

  it("onEvicted() on a chunk this instance never fetched is a harmless no-op", () => {
    const p = makePrefetcher();
    expect(() => p.onEvicted("never-fetched")).not.toThrow();
  });

  it("stamps DecodedPayload.generation with getGeneration() as read when the fetch attempt starts, not when it resolves", async () => {
    // See `MediaElementEngine`'s "Seek generations" docstring / `DecodedPayload
    // .generation`: PlayerContext uses this to recognize (and drop) a
    // fetch that was requested under an abandoned seek target by the
    // time it actually arrives.
    let generation = 5;
    const resolvers = new Map<string, () => void>();
    const fetchImpl = vi.fn((url: string) => {
      return new Promise<Response>((resolve) => {
        const isWebm = url.includes(".webm");
        resolvers.set(isWebm ? "webm" : "json", () =>
          resolve(
            isWebm
              ? jsonResponse(200, {})
              : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
          ),
        );
      });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1, getGeneration: () => generation });
    p.setPlayhead("c0"); // fetch starts now, at generation 5

    await vi.waitFor(() => expect(resolvers.has("webm")).toBe(true));
    generation = 9; // the "user seeked again" -- generation moves on before this fetch resolves
    resolvers.get("webm")!();
    await vi.waitFor(() => expect(resolvers.has("json")).toBe(true));
    resolvers.get("json")!();

    await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));
    expect(decodedPayloads[0][1].generation).toBe(5); // stamped at request time, not delivery time
  });

  it("defaults DecodedPayload.generation to 0 when no getGeneration dep is supplied", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".webm")) return jsonResponse(200, {});
      return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));
    expect(decodedPayloads[0][1].generation).toBe(0);
  });

  it("does not fetch skipped chunks", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".webm")) return jsonResponse(200, {});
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

  describe("M10.3: no decode, no stretch -- the fetched payload passes through unmodified", () => {
    it("buffer is the raw fetched ArrayBuffer, and words/durationS are the server's numbers verbatim, at any configured speed", async () => {
      const fetchImpl = vi.fn(async (url: string) => {
        if (url.includes(".webm")) return jsonResponse(200, {});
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
      // `settings.s` no longer has any effect on the fetched payload at all
      // (speed is `element.playbackRate` now, applied entirely outside the
      // Prefetcher) -- pick a non-1.0 value to prove that.
      const p = makePrefetcher({ fetchImpl, aheadCount: 1, settings: { e: "kokoro", v: "af_heart", s: "2.0" } });
      p.setPlayhead("c0");
      await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));

      const [, payload] = decodedPayloads[0];
      expect(payload.buffer).toBeInstanceOf(ArrayBuffer);
      expect(payload.durationS).toBe(10); // NOT divided by rate
      expect(payload.words).toEqual([
        { w: "hi", s: 1, e: 2, char_start: 0, char_end: 2 }, // s/e untouched
        { w: "there", s: 2, e: 4, char_start: 3, char_end: 8 },
      ]);
    });
  });
  describe("chunk.ready refetch dedupe", () => {
    function gatedFetch() {
      const webmCalls: string[] = [];
      const gates: Array<() => void> = [];
      const fetchImpl = vi.fn(async (url: string) => {
        if (url.includes(".webm")) {
          webmCalls.push(url);
          await new Promise<void>((r) => gates.push(r));
          return jsonResponse(200, {});
        }
        return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
      });
      return { fetchImpl, webmCalls, gates };
    }

    it("does not start a second fetch for a chunk whose fetch is already in flight", async () => {
      const { fetchImpl, webmCalls } = gatedFetch();
      const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
      p.setPlayhead("c0"); // c0 fetch now in flight (gated)
      await vi.waitFor(() => expect(webmCalls.length).toBe(1));
      p.onChunkReadyEvent("c0");
      p.onChunkReadyEvent("c0");
      await new Promise((r) => setTimeout(r, 0));
      expect(webmCalls.length).toBe(1);
    });

    it("a stale decoded-but-undelivered payload is dropped and refetched exactly once", async () => {
      const { fetchImpl, webmCalls, gates } = gatedFetch();
      const p = makePrefetcher({ fetchImpl, aheadCount: 2, startChunkId: "c0" });
      p.setPlayhead("c0"); // c0 + c1 in flight
      await vi.waitFor(() => expect(webmCalls.length).toBe(2));
      gates[1](); // c1 decodes while blocked behind c0 -> pendingDelivery
      await new Promise((r) => setTimeout(r, 5));
      expect(decodedPayloads).toEqual([]);
      p.onChunkReadyEvent("c1"); // stale -> refetch (3rd webm fetch)
      p.onChunkReadyEvent("c1"); // must NOT start a 4th
      await new Promise((r) => setTimeout(r, 5));
      expect(webmCalls.length).toBe(3);
      gates[0](); // c0
      gates[2](); // the refetched c1
      await vi.waitFor(() => expect(decodedPayloads.map(([id]) => id)).toEqual(["c0", "c1"]));
    });
  });

  describe("delivery generation stamping", () => {
    it("stamps with the generation the anchor was set in, not the one the fetch started in", async () => {
      let gen = 0;
      const gates = new Map<string, () => void>();
      const fetchImpl = vi.fn(async (url: string) => {
        if (url.includes(".webm")) {
          await new Promise<void>((r) => gates.set(url.match(/audio\/(c\d)\./)![1], r));
          return jsonResponse(200, {});
        }
        return jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });
      });
      const p = makePrefetcher({ fetchImpl, aheadCount: 2, startChunkId: "c0", getGeneration: () => gen });
      p.setPlayhead("c0"); // fetches start at generation 0
      await vi.waitFor(() => expect(gates.size).toBe(2));
      gen = 1; // a seek bumped the engine generation...
      p.resetDeliveryAnchor("c0"); // ...and re-anchored the prefetcher
      gates.get("c0")!();
      await vi.waitFor(() => expect(decodedPayloads.length).toBe(1));
      expect(decodedPayloads[0][1].generation).toBe(1);
      gen = 2; // generation moves on WITHOUT a re-anchor (voice/settings change)
      gates.get("c1")!();
      await vi.waitFor(() => expect(decodedPayloads.length).toBe(2));
      expect(decodedPayloads[1][1].generation).toBe(1); // stale vs. engine's 2 -> dropped by appendChunk
    });
  });
});

describe("Prefetcher: skip set changing mid-playback", () => {
  const ok = async (url: string) =>
    url.includes(".webm")
      ? jsonResponse(200, {})
      : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false });

  for (const [label, skippedAtFirst, skippedLater] of [
    ["a chunk before the playhead stops being skipped", true, false],
    ["a chunk before the playhead becomes skipped", false, true],
  ] as const) {
    it(`keeps delivering in order when ${label}`, async () => {
      const chunks = Array.from({ length: 8 }, (_, i) => makeChunk(`c${i}`, i));
      let skipC0 = skippedAtFirst;
      const delivered: string[] = [];
      const p = new Prefetcher({
        docId: "doc1",
        settings: { e: "kokoro", v: "af_heart", s: "1.0" },
        chunks,
        isChunkSkipped: (c) => c.id === "c0" && skipC0,
        audioUrl,
        fetchImpl: vi.fn(ok),
        onDecoded: (id) => delivered.push(id),
        onFailed: () => {},
        postPriority: async () => {},
        startChunkId: "c2",
      });
      p.setPlayhead("c2"); // fetches c2, c3, c4
      await vi.waitFor(() => expect(delivered).toEqual(["c2", "c3", "c4"]));
      skipC0 = skippedLater; // e.g. the doc's skip prefs reloaded
      p.setPlayhead("c3"); // window c3..c5: only c5 is new
      p.setPlayhead("c4"); // c6
      await vi.waitFor(() => expect(delivered).toEqual(["c2", "c3", "c4", "c5", "c6"]));
    });
  }
});

describe("Prefetcher: recovering a wedged in-order walk", () => {
  it("re-anchoring behind chunks already delivered does not hold back the next one", async () => {
    const chunks = Array.from({ length: 6 }, (_, i) => makeChunk(`c${i}`, i));
    const delivered: string[] = [];
    const p = new Prefetcher({
      docId: "doc1",
      settings: { e: "kokoro", v: "af_heart", s: "1.0" },
      chunks,
      isChunkSkipped: () => false,
      audioUrl,
      fetchImpl: vi.fn(async (url: string) =>
        url.includes(".webm")
          ? jsonResponse(200, {})
          : jsonResponse(200, { words: [], timing_source: "native", duration_s: 1, degraded: false }),
      ),
      onDecoded: (id) => delivered.push(id),
      onFailed: () => {},
      postPriority: async () => {},
      startChunkId: "c0",
    });
    p.setPlayhead("c0"); // c0, c1, c2
    await vi.waitFor(() => expect(delivered).toEqual(["c0", "c1", "c2"]));
    // Resuming from pause while playing c0: auto-rewind (or skip back) seeks
    // back inside the buffer and re-anchors at c0, though c1 and c2 are
    // already in the engine's buffer. This used to wedge the walk on c1
    // (already handed over, never pending again), so c3 was held back and
    // playback stalled at the end of c2 after every resume.
    p.resetDeliveryAnchor("c0");
    p.setPlayhead("c1"); // fetches c3
    await vi.waitFor(() => expect(delivered).toEqual(["c0", "c1", "c2", "c3"]));
    expect(p.isAwaitingDelivery("c3")).toBe(false);

    p.resetDeliveryAnchor("c3"); // the watchdog's recovery: a harmless no-op here
    expect(delivered).toEqual(["c0", "c1", "c2", "c3"]);
  });
});
