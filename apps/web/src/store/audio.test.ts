import { describe, expect, it } from "vitest";
import { DecodedChunkCache, type DecodedChunk, useAudioStore } from "./audio";

function makeChunk(durationS: number): DecodedChunk {
  return {
    buffer: { duration: durationS } as unknown as AudioBuffer,
    words: [],
    timingSource: "native",
    durationS,
  };
}

describe("DecodedChunkCache", () => {
  it("evicts the oldest entry once the duration budget is exceeded and fires onEvict", () => {
    const cache = new DecodedChunkCache(10 /* maxDurationS */, 200 /* maxEntries */);
    const evicted: string[] = [];
    cache.setOnEvict((id) => evicted.push(id));

    cache.set("a", makeChunk(4));
    cache.set("b", makeChunk(4));
    expect(evicted).toEqual([]);
    expect(cache.has("a")).toBe(true);

    cache.set("c", makeChunk(4)); // total would be 12 > 10 -> evict oldest ("a")
    expect(evicted).toEqual(["a"]);
    expect(cache.has("a")).toBe(false);
    expect(cache.has("b")).toBe(true);
    expect(cache.has("c")).toBe(true);
  });

  it("refreshes recency on get(), so a recently-read chunk survives longer than an untouched one", () => {
    const cache = new DecodedChunkCache(10, 200);
    const evicted: string[] = [];
    cache.setOnEvict((id) => evicted.push(id));

    cache.set("a", makeChunk(4));
    cache.set("b", makeChunk(4));
    cache.get("a"); // touch "a" -- "b" is now the oldest
    cache.set("c", makeChunk(4)); // total 12 > 10 -> evict oldest, which is now "b"

    expect(evicted).toEqual(["b"]);
    expect(cache.has("a")).toBe(true);
    expect(cache.has("c")).toBe(true);
  });

  it("never evicts down to zero entries, even for a single chunk longer than the budget", () => {
    const cache = new DecodedChunkCache(10, 200);
    const evicted: string[] = [];
    cache.setOnEvict((id) => evicted.push(id));

    cache.set("a", makeChunk(50)); // over budget alone
    expect(evicted).toEqual([]);
    expect(cache.has("a")).toBe(true);
  });

  it("enforces the entry-count backstop even when the duration budget isn't exceeded", () => {
    const cache = new DecodedChunkCache(1000 /* generous duration budget */, 2 /* maxEntries */);
    const evicted: string[] = [];
    cache.setOnEvict((id) => evicted.push(id));

    cache.set("a", makeChunk(0.1));
    cache.set("b", makeChunk(0.1));
    cache.set("c", makeChunk(0.1)); // 3rd entry, tiny durations -> entry-count backstop evicts "a"

    expect(evicted).toEqual(["a"]);
    expect(cache.size).toBe(2);
  });

  it("clear() does not fire onEvict for its entries", () => {
    const cache = new DecodedChunkCache(10, 200);
    const evicted: string[] = [];
    cache.setOnEvict((id) => evicted.push(id));

    cache.set("a", makeChunk(4));
    cache.set("b", makeChunk(4));
    cache.clear();

    expect(evicted).toEqual([]);
    expect(cache.size).toBe(0);
  });

  it("delete() removes the entry and updates the duration budget without firing onEvict", () => {
    const cache = new DecodedChunkCache(10, 200);
    const evicted: string[] = [];
    cache.setOnEvict((id) => evicted.push(id));

    cache.set("a", makeChunk(4));
    cache.delete("a");
    cache.set("b", makeChunk(4));
    cache.set("c", makeChunk(4));
    // Total live duration is only 8 (a's 4 was subtracted by delete()), so
    // adding "c" must not evict "b".
    expect(evicted).toEqual([]);
    expect(cache.has("b")).toBe(true);
    expect(cache.has("c")).toBe(true);
  });
});

describe("useAudioStore - setPlayhead", () => {
  it("atomically updates both currentChunkId and positionOffsetS to prevent clock jitter at chunk boundaries", () => {
    const store = useAudioStore.getState();

    // Start with chunk "a" at offset 2.5s
    store.initForDoc("doc1", { e: "engine1", v: "voice1", s: "1.0" });
    store.setPlayhead("chunk-a", 2.5);
    let state = useAudioStore.getState();
    expect(state.currentChunkId).toBe("chunk-a");
    expect(state.positionOffsetS).toBe(2.5);

    // Move to a new chunk "b" at offset 0.1s (simulating a chunk boundary)
    // The key requirement: both fields must be updated atomically in a single
    // setState call to prevent intermediate states where the chunk ID and
    // offset are out of sync (which would cause clock dips/jumps).
    store.setPlayhead("chunk-b", 0.1);
    state = useAudioStore.getState();
    expect(state.currentChunkId).toBe("chunk-b");
    expect(state.positionOffsetS).toBe(0.1);

    // Verify we can also update offset while keeping the same chunk ID
    store.setPlayhead("chunk-b", 0.5);
    state = useAudioStore.getState();
    expect(state.currentChunkId).toBe("chunk-b");
    expect(state.positionOffsetS).toBe(0.5);
  });
});
