import { describe, it, expect } from "vitest";
import { handOverCachedAfter, walkOnNeedChunk, type NeedChunkDeps } from "./needChunk";

describe("walkOnNeedChunk", () => {
  it("schedules all contiguous cached chunks from the starting point", () => {
    const scheduled: Array<{ id: string; payload: string }> = [];
    const cache = new Map<string, string>([
      ["c1", "buf1"],
      ["c2", "buf2"],
      ["c3", "buf3"],
    ]);
    const deps: NeedChunkDeps<string> = {
      getCached: (id) => cache.get(id),
      resetDeliveryAnchor: () => {}, // no side effects
      schedule: (id, payload) => scheduled.push({ id, payload }),
      nextPlayableChunkId: (id) => {
        const ids = ["c1", "c2", "c3"];
        const idx = ids.indexOf(id);
        return idx >= 0 && idx < ids.length - 1 ? ids[idx + 1] : undefined;
      },
      requestChunk: () => {}, // no gap, so never called
    };

    walkOnNeedChunk("c1", deps);
    expect(scheduled).toEqual([
      { id: "c1", payload: "buf1" },
      { id: "c2", payload: "buf2" },
      { id: "c3", payload: "buf3" },
    ]);
  });

  it("stops at a gap and requests the gap chunk", () => {
    const scheduled: Array<{ id: string; payload: string }> = [];
    const requested: string[] = [];
    const cache = new Map<string, string>([
      ["c1", "buf1"],
      ["c2", "buf2"],
      // c3 is missing
      ["c4", "buf4"],
    ]);
    const deps: NeedChunkDeps<string> = {
      getCached: (id) => cache.get(id),
      resetDeliveryAnchor: () => {}, // no side effects
      schedule: (id, payload) => scheduled.push({ id, payload }),
      nextPlayableChunkId: (id) => {
        const ids = ["c1", "c2", "c3", "c4"];
        const idx = ids.indexOf(id);
        return idx >= 0 && idx < ids.length - 1 ? ids[idx + 1] : undefined;
      },
      requestChunk: (id) => requested.push(id),
    };

    walkOnNeedChunk("c1", deps);
    expect(scheduled).toEqual([
      { id: "c1", payload: "buf1" },
      { id: "c2", payload: "buf2" },
    ]);
    expect(requested).toEqual(["c3"]);
  });

  it("does not schedule a chunk that becomes cached only as a side effect of resetDeliveryAnchor", () => {
    const scheduled: Array<{ id: string; payload: string }> = [];
    const requested: string[] = [];

    // Simulates: c1 was already cached; resetDeliveryAnchor on c2 has a
    // side effect (via onDecoded) that schedules c2; we should NOT schedule
    // c2 again here. After c2, c3 is not cached, so we stop there.
    const cache = new Map<string, string>([["c1", "buf1"]]);
    const deps: NeedChunkDeps<string> = {
      getCached: (id) => cache.get(id),
      resetDeliveryAnchor: (id) => {
        // Simulate the side effect: if resetDeliveryAnchor on c2, it
        // "delivers" c2 (was sitting undelivered in pendingDelivery from an
        // earlier out-of-order decode), populating the cache.
        if (id === "c2") {
          cache.set("c2", "buf2");
        }
      },
      schedule: (id, payload) => scheduled.push({ id, payload }),
      nextPlayableChunkId: (id) => {
        const ids = ["c1", "c2", "c3"];
        const idx = ids.indexOf(id);
        return idx >= 0 && idx < ids.length - 1 ? ids[idx + 1] : undefined;
      },
      requestChunk: (id) => requested.push(id),
    };

    walkOnNeedChunk("c1", deps);
    // c1 was cached before -> scheduled
    // c2 was not cached before resetDeliveryAnchor, but resetDeliveryAnchor
    // added it to cache -> should NOT be scheduled again (scheduled already
    // by the side effect)
    // c3 is never cached -> stop here
    expect(scheduled).toEqual([{ id: "c1", payload: "buf1" }]);
    expect(requested).toEqual(["c3"]);
  });

  it("handles starting at a gap", () => {
    const scheduled: Array<{ id: string; payload: string }> = [];
    const requested: string[] = [];
    const cache = new Map<string, string>([
      // nothing cached initially
      ["c2", "buf2"],
    ]);
    const deps: NeedChunkDeps<string> = {
      getCached: (id) => cache.get(id),
      resetDeliveryAnchor: () => {}, // no side effects
      schedule: (id, payload) => scheduled.push({ id, payload }),
      nextPlayableChunkId: (id) => {
        const ids = ["c1", "c2", "c3"];
        const idx = ids.indexOf(id);
        return idx >= 0 && idx < ids.length - 1 ? ids[idx + 1] : undefined;
      },
      requestChunk: (id) => requested.push(id),
    };

    walkOnNeedChunk("c1", deps);
    // c1 is not cached -> stop immediately
    expect(scheduled).toEqual([]);
    expect(requested).toEqual(["c1"]);
  });

  it("terminates when nextPlayableChunkId returns undefined (end of document)", () => {
    const scheduled: Array<{ id: string; payload: string }> = [];
    const requested: string[] = [];
    const cache = new Map<string, string>([
      ["c1", "buf1"],
      ["c2", "buf2"],
    ]);
    const deps: NeedChunkDeps<string> = {
      getCached: (id) => cache.get(id),
      resetDeliveryAnchor: () => {}, // no side effects
      schedule: (id, payload) => scheduled.push({ id, payload }),
      nextPlayableChunkId: (id) => {
        const ids = ["c1", "c2"];
        const idx = ids.indexOf(id);
        return idx >= 0 && idx < ids.length - 1 ? ids[idx + 1] : undefined;
      },
      requestChunk: (id) => requested.push(id),
    };

    walkOnNeedChunk("c1", deps);
    // Both chunks cached and scheduled; no next chunk -> no request
    expect(scheduled).toEqual([
      { id: "c1", payload: "buf1" },
      { id: "c2", payload: "buf2" },
    ]);
    expect(requested).toEqual([]);
  });

  it("mixes cached before, side-effect-delivered, and gap scenarios", () => {
    // A more complex scenario: c1 cached before, c2 delivered by side
    // effect, c3 is a gap, c4 is after the gap (never reached in this walk)
    const scheduled: Array<{ id: string; payload: string }> = [];
    const requested: string[] = [];
    const cache = new Map<string, string>([
      ["c1", "buf1"],
      ["c4", "buf4"], // c4 exists but should not be reached
    ]);
    const deps: NeedChunkDeps<string> = {
      getCached: (id) => cache.get(id),
      resetDeliveryAnchor: (id) => {
        if (id === "c2") {
          cache.set("c2", "buf2");
        }
      },
      schedule: (id, payload) => scheduled.push({ id, payload }),
      nextPlayableChunkId: (id) => {
        const ids = ["c1", "c2", "c3", "c4"];
        const idx = ids.indexOf(id);
        return idx >= 0 && idx < ids.length - 1 ? ids[idx + 1] : undefined;
      },
      requestChunk: (id) => requested.push(id),
    };

    walkOnNeedChunk("c1", deps);
    expect(scheduled).toEqual([{ id: "c1", payload: "buf1" }]);
    expect(requested).toEqual(["c3"]);
  });
});

describe("handOverCachedAfter", () => {
  const ids = ["c1", "c2", "c3", "c4"];
  const run = (cached: string[], buffered: string[] = []) => {
    const log: string[] = [];
    handOverCachedAfter("c1", {
      getCached: (id) => (cached.includes(id) ? id : undefined),
      schedule: (id) => log.push(id),
      nextPlayableChunkId: (id) => ids[ids.indexOf(id) + 1],
      isBuffered: (id) => buffered.includes(id),
      resetDeliveryAnchor: (id) => log.push(`on after ${id}`),
    });
    return log;
  };

  it("a part that had to be loaded again is followed by the ones loaded before", () => {
    expect(run(["c1", "c2", "c3"])).toEqual(["c2", "c3", "on after c3"]);
  });

  it("does nothing in ordinary reading on, or for what the player has", () => {
    expect(run(["c1"])).toEqual([]);
    expect(run(["c1", "c2"], ["c1", "c2"])).toEqual([]);
  });
});
