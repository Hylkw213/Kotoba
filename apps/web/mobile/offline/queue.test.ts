/**
 * Pure-core tests for the position outbox -- no IndexedDB, no service
 * worker, no `fetch`. `OutboxStore`/`ReplayDeps` are hand-rolled in-memory
 * fakes, in the same spirit as `needChunk.test.ts`/`panelResize.test.ts`
 * (this repo's models for the pure-core + thin-shell pattern -- see
 * `queue.ts`'s file comment). The real IndexedDB-backed `OutboxStore`
 * (`db.ts`'s `getOutboxRow`/`putOutboxRow`/...) and the real network
 * `ReplayDeps.putPosition` are `sw.ts`'s job to wire up; `sw.test.ts`
 * covers that wiring and the `handleDoc`/`handlePosition` integration.
 */
import { describe, expect, it } from "vitest";
import type { Document } from "../../src/api/types";
import type { OutboxRecord } from "./db";
import {
  dequeuePosition,
  enqueuePosition,
  overlayPositionOnDocument,
  replayOutbox,
  type OutboxStore,
  type ReplayDeps,
} from "./queue";

function makeFakeStore(): OutboxStore & { rows: Map<string, OutboxRecord> } {
  const rows = new Map<string, OutboxRecord>();
  return {
    rows,
    async get(docId) {
      return rows.get(docId);
    },
    async put(record) {
      rows.set(record.docId, record);
    },
    async delete(docId) {
      rows.delete(docId);
    },
    async list() {
      return [...rows.values()];
    },
  };
}

function makeRow(overrides: Partial<OutboxRecord> = {}): OutboxRecord {
  return {
    docId: "doc-1",
    position_sentence_id: "s-1",
    position_offset_s: 1,
    queuedAt: 1000,
    ...overrides,
  };
}

// Only the fields `overlayPositionOnDocument` and its callers actually
// touch/carry-forward matter here -- cast rather than filling out every
// `Document` field, since this is pure data plumbing with no runtime
// dependence on the rest of the shape.
function makeDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-1",
    title: "Some Book",
    position_sentence_id: "old-sentence",
    position_offset_s: 0,
    reading_progress: 0.42,
    status: "ready",
    ...overrides,
  } as unknown as Document;
}

describe("enqueuePosition: coalescing", () => {
  it("N writes for the same doc leave exactly one row, with the LATEST values", async () => {
    const store = makeFakeStore();
    await enqueuePosition(store, "doc-1", { position_sentence_id: "s-1", position_offset_s: 1 }, 1000);
    await enqueuePosition(store, "doc-1", { position_sentence_id: "s-2", position_offset_s: 2 }, 2000);
    const last = await enqueuePosition(store, "doc-1", { position_sentence_id: "s-3", position_offset_s: 3 }, 3000);

    // The row `enqueuePosition` hands back is exactly the one it just
    // wrote -- `handlePosition` relies on this to build the synthesized
    // 200's patched Document without a second round-trip.
    expect(last).toEqual({ docId: "doc-1", position_sentence_id: "s-3", position_offset_s: 3, queuedAt: 3000 });

    const rows = await store.list();
    expect(rows).toHaveLength(1);
    expect(rows[0]).toEqual({
      docId: "doc-1",
      position_sentence_id: "s-3",
      position_offset_s: 3,
      queuedAt: 3000,
    });
  });

  it("never appends -- the row count is bounded by the number of DISTINCT docs, not the number of writes", async () => {
    const store = makeFakeStore();
    for (let i = 0; i < 50; i++) {
      await enqueuePosition(store, "doc-1", { position_sentence_id: `s-${i}`, position_offset_s: i }, i);
    }
    expect(await store.list()).toHaveLength(1);
  });

  it("different docs get their own rows (coalescing is per-doc, not global)", async () => {
    const store = makeFakeStore();
    await enqueuePosition(store, "doc-1", { position_sentence_id: "s-1", position_offset_s: 1 }, 1000);
    await enqueuePosition(store, "doc-2", { position_sentence_id: "s-9", position_offset_s: 9 }, 1000);
    const rows = await store.list();
    expect(rows.map((r) => r.docId).sort()).toEqual(["doc-1", "doc-2"]);
  });
});

describe("dequeuePosition", () => {
  it("removes the queued row for that doc only", async () => {
    const store = makeFakeStore();
    await enqueuePosition(store, "doc-1", { position_sentence_id: "s-1", position_offset_s: 1 }, 1000);
    await enqueuePosition(store, "doc-2", { position_sentence_id: "s-2", position_offset_s: 2 }, 1000);
    await dequeuePosition(store, "doc-1");
    expect(await store.get("doc-1")).toBeUndefined();
    expect(await store.get("doc-2")).toBeTruthy();
  });
});

describe("overlayPositionOnDocument", () => {
  it("patches only position_sentence_id/position_offset_s, carrying everything else forward unchanged", () => {
    const doc = makeDoc({ position_sentence_id: "old-sentence", position_offset_s: 0, reading_progress: 0.42 });
    const row = makeRow({ position_sentence_id: "new-sentence", position_offset_s: 12.5 });

    const patched = overlayPositionOnDocument(doc, row);

    expect(patched.position_sentence_id).toBe("new-sentence");
    expect(patched.position_offset_s).toBe(12.5);
    // reading_progress is NOT recomputed -- see queue.ts's docstring for
    // why (it needs server-side sentence-offset logic this file doesn't
    // have). The stale cosmetic value is carried forward as-is.
    expect(patched.reading_progress).toBe(0.42);
    expect(patched.title).toBe(doc.title);
    expect(patched.id).toBe(doc.id);
  });

  it("does not mutate the original Document object", () => {
    const doc = makeDoc();
    const row = makeRow({ position_sentence_id: "new-sentence" });
    overlayPositionOnDocument(doc, row);
    expect(doc.position_sentence_id).toBe("old-sentence");
  });
});

describe("replayOutbox", () => {
  function makeReplayDeps(
    store: OutboxStore,
    putPosition: ReplayDeps["putPosition"],
  ): ReplayDeps {
    return {
      listRows: () => store.list(),
      deleteRow: (docId) => store.delete(docId),
      putPosition,
    };
  }

  it("replays each queued row with a real PUT and deletes it on success", async () => {
    const store = makeFakeStore();
    await enqueuePosition(store, "doc-1", { position_sentence_id: "s-1", position_offset_s: 1 }, 1000);
    const putCalls: Array<{ docId: string; row: OutboxRecord }> = [];
    const deps = makeReplayDeps(store, async (docId, row) => {
      putCalls.push({ docId, row });
    });

    const results = await replayOutbox(deps);

    expect(results).toEqual([{ docId: "doc-1", ok: true }]);
    expect(putCalls).toHaveLength(1);
    expect(putCalls[0].docId).toBe("doc-1");
    expect(await store.get("doc-1")).toBeUndefined(); // deleted after ack
  });

  it("leaves the row intact when the replay PUT fails (transient failure, not a lost write)", async () => {
    const store = makeFakeStore();
    await enqueuePosition(store, "doc-1", { position_sentence_id: "s-1", position_offset_s: 1 }, 1000);
    const deps = makeReplayDeps(store, async () => {
      throw new Error("still offline");
    });

    const results = await replayOutbox(deps);

    expect(results).toEqual([{ docId: "doc-1", ok: false }]);
    // Still queued -- a transient failure must not lose the write. The
    // next trigger (another `sync`, or the shell's `message`) retries it.
    expect(await store.get("doc-1")).toBeTruthy();
  });

  it("replays independently per doc: one failure doesn't block another doc's successful replay or deletion", async () => {
    const store = makeFakeStore();
    await enqueuePosition(store, "doc-fail", { position_sentence_id: "s-1", position_offset_s: 1 }, 1000);
    await enqueuePosition(store, "doc-ok", { position_sentence_id: "s-2", position_offset_s: 2 }, 2000);
    const deps = makeReplayDeps(store, async (docId) => {
      if (docId === "doc-fail") throw new Error("nope");
    });

    const results = await replayOutbox(deps);

    expect(results.sort((a, b) => a.docId.localeCompare(b.docId))).toEqual([
      { docId: "doc-fail", ok: false },
      { docId: "doc-ok", ok: true },
    ]);
    expect(await store.get("doc-fail")).toBeTruthy();
    expect(await store.get("doc-ok")).toBeUndefined();
  });

  // The conflict rule: client-wins, UNCONDITIONALLY -- see queue.ts's
  // `replayOutbox` docstring for the full reasoning (no
  // `position_updated_at` anywhere to compare against). Proven here by
  // construction: replay sends EXACTLY the locally-queued row, with no
  // opportunity for anything "server-side" to influence what gets sent --
  // `ReplayDeps` doesn't even expose a way to read a server position
  // before writing.
  it("client-wins: replays exactly the locally-queued position, unconditionally, regardless of how much time has passed", async () => {
    const store = makeFakeStore();
    // A position queued a long time ago (simulating a device that has
    // been offline for hours) -- still replayed verbatim, no staleness
    // check, no attempt to ask the server "did something newer happen?".
    await enqueuePosition(
      store,
      "doc-1",
      { position_sentence_id: "s-old-but-local", position_offset_s: 555 },
      1,
    );
    let sentRow: OutboxRecord | undefined;
    const deps = makeReplayDeps(store, async (_docId, row) => {
      sentRow = row;
    });

    await replayOutbox(deps);

    expect(sentRow?.position_sentence_id).toBe("s-old-but-local");
    expect(sentRow?.position_offset_s).toBe(555);
  });

  it("replays rows oldest-queuedAt-first, for deterministic ordering", async () => {
    const store = makeFakeStore();
    await enqueuePosition(store, "doc-b", { position_sentence_id: "b", position_offset_s: 0 }, 200);
    await enqueuePosition(store, "doc-a", { position_sentence_id: "a", position_offset_s: 0 }, 100);
    const order: string[] = [];
    const deps = makeReplayDeps(store, async (docId) => {
      order.push(docId);
    });

    await replayOutbox(deps);

    expect(order).toEqual(["doc-a", "doc-b"]);
  });

  it("is a no-op when nothing is queued", async () => {
    const store = makeFakeStore();
    const deps = makeReplayDeps(store, async () => {});
    expect(await replayOutbox(deps)).toEqual([]);
  });
});
