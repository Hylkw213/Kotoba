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

  it("410 marks the chunk failed and skips it (no retry)", async () => {
    const fetchImpl = vi.fn(async (url: string) => {
      if (url.includes(".opus")) return jsonResponse(410, { status: "failed", error: "hallucination guard gave up" });
      return jsonResponse(200, {});
    });
    const p = makePrefetcher({ fetchImpl, aheadCount: 1 });
    p.setPlayhead("c0");
    await vi.waitFor(() => expect(failedChunks.length).toBe(1));
    expect(failedChunks[0]).toEqual(["c0", "hallucination guard gave up"]);
    expect(decodedPayloads).toEqual([]);

    // Re-requesting doesn't refetch a known-failed chunk.
    p.requestChunk("c0");
    await Promise.resolve();
    expect(fetchImpl).toHaveBeenCalledTimes(1);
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
});
