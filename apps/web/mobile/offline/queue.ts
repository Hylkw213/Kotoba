/**
 * The position outbox -- PURE (no `indexedDB`/`caches`/`fetch`/`self`, just
 * plain data and injected async functions), per the M7 plan's "M7.3" and
 * the repo's pure-core + thin-shell convention (`lib/panelResize.ts`,
 * `player/needChunk.ts`). `sw.ts` is the thin shell: it wires the
 * functions below to the real `db.ts` (IndexedDB) and a real `fetch`, and
 * calls them from `handlePosition` (queue a failed write) and the
 * `sync`/`message` handlers (replay). Keeping the ORDERING/COALESCING/
 * REPLAY *decisions* here means they're unit-testable with plain
 * in-memory fakes -- no jsdom fakery of IndexedDB or the SW APIs required
 * (see `queue.test.ts`).
 *
 * Row shape (`OutboxRecord`) lives in `db.ts`, not here -- it's the
 * IndexedDB store's row, and this file has no business owning a second,
 * possibly-diverging definition of it. This file only owns what to DO
 * with rows: build one, replay one, overlay one onto a `Document`.
 */
import type { Document, PositionUpdate } from "../../src/api/types";
import type { OutboxRecord } from "./db";

/** What `queue.ts` needs from the outbox storage layer -- deliberately
 * NOT `db.ts`'s `IDBDatabase`-taking functions directly, so this file
 * (and its tests) never touch IndexedDB at all. `sw.ts` builds this from
 * an open `IDBDatabase` with `{ get: (id) => getOutboxRow(db, id), put:
 * (row) => putOutboxRow(db, row), delete: (id) => deleteOutboxRow(db, id),
 * list: () => listOutboxRows(db) }`. */
export interface OutboxStore {
  get(docId: string): Promise<OutboxRecord | undefined>;
  put(record: OutboxRecord): Promise<void>;
  delete(docId: string): Promise<void>;
  list(): Promise<OutboxRecord[]>;
}

/**
 * Queues `update` for `docId`, OVERWRITING whatever row was already
 * queued for that doc -- never appending. This is the coalescing the plan
 * calls for ("coalesced to one row per document ... only the latest
 * position matters"): the position PUT fires every 5s while playing, plus
 * on pause/`beforeunload`/doc-close, so an appending queue would grow
 * without bound over a long offline stretch. `OutboxStore.put` is a
 * `docId`-keyed replace (see `db.ts`'s `OUTBOX_STORE` comment) -- this
 * function's whole contract is to always go through that single `put`,
 * never a per-write id, so `queue.test.ts` can prove coalescing purely by
 * calling this N times and checking `store.list()` comes back with one row.
 */
export async function enqueuePosition(
  store: OutboxStore,
  docId: string,
  update: PositionUpdate,
  now: number,
): Promise<OutboxRecord> {
  const row: OutboxRecord = {
    docId,
    position_sentence_id: update.position_sentence_id,
    position_offset_s: update.position_offset_s,
    queuedAt: now,
  };
  await store.put(row);
  // Handed back so `sw.ts`'s `handlePosition` can build the synthesized
  // `200`'s patched `Document` from the exact row just written, with no
  // second round-trip through `store.get` needed.
  return row;
}

/** Drops the queued row for `docId` -- called once it's superseded: a
 * fresh successful network PUT for the same doc (`handlePosition`), or a
 * successful replay (`replayOutbox`, below). */
export async function dequeuePosition(store: OutboxStore, docId: string): Promise<void> {
  await store.delete(docId);
}

/**
 * Shallow-patches `doc`'s position fields from a queued outbox `row` --
 * the merge behind the plan's non-negotiable #3 (`GET /api/docs/{id}`
 * must return the locally-patched position) and #4 (a failed `PUT`
 * synthesizes a `200` carrying the patched `Document`). `sw.ts` calls
 * this from THREE places: `handleDoc`'s two seams (fresh network response
 * AND cache-fallback response -- see that function's comment for why
 * BOTH matter) and `handlePosition`'s failure path.
 *
 * Deliberately does NOT touch `reading_progress`: recomputing it needs
 * server-side sentence-offset logic this file has no access to (the
 * server derives it from the full chunk/sentence map, not from the two
 * raw fields a position write carries). Carrying the previous cached
 * value forward is correct enough -- it's a cosmetic "N% read" library
 * bar, not something playback/seeking depends on, and it self-corrects
 * the moment the next PUT actually reaches the server. See the plan's
 * M7.3 section ("Do not try to recompute reading_progress").
 */
export function overlayPositionOnDocument(doc: Document, row: OutboxRecord): Document {
  return {
    ...doc,
    position_sentence_id: row.position_sentence_id,
    position_offset_s: row.position_offset_s,
  };
}

/** What `replayOutbox` needs to actually replay a row -- again an
 * injected abstraction so this stays testable with in-memory fakes (no
 * real IndexedDB, no real network). `sw.ts` wires `putPosition` to a real
 * `fetch` PUT against `/api/docs/{docId}/position`. */
export interface ReplayDeps {
  listRows(): Promise<OutboxRecord[]>;
  deleteRow(docId: string): Promise<void>;
  /** Performs the real network write for `row`. Must REJECT (throw) on
   * anything other than a successful ack -- `replayOutbox` treats a
   * thrown `putPosition` as "still offline/transient failure, leave the
   * row queued", not as "conflict, do something clever" (see this
   * function's docstring below). */
  putPosition(docId: string, row: OutboxRecord): Promise<void>;
}

export interface ReplayResult {
  docId: string;
  ok: boolean;
}

/**
 * Replays every queued row with a real `PUT`, deleting the row once it's
 * acked. Rows are replayed oldest-`queuedAt`-first purely for
 * deterministic, debuggable ordering -- there is no cross-doc ordering
 * requirement (each row targets a different document, so the order
 * between them can't itself cause a correctness problem).
 *
 * **The conflict rule is client-wins, UNCONDITIONALLY -- by construction,
 * not by choice of algorithm.** This function never fetches the
 * document's current server-side position before replaying; it just PUTs
 * the queued row. That is deliberate, not an oversight: the `documents`
 * table has no `position_updated_at` column, and neither `PositionUpdate`
 * nor `Document` carries any timestamp over the wire, so "did another
 * device move further while this one was offline?" is not a question
 * this client can ask, let alone answer, without a backend change --
 * which is out of scope for this milestone. Client-wins is correct for
 * the case this whole outbox exists for (one device goes offline, queues
 * writes, comes back) and wrong only in the narrower case where a SECOND
 * device also advanced this same document's position while the first was
 * offline -- in which case replay clobbers that second device's progress.
 * That is a known, accepted gap (see the plan's "Hard constraints found
 * by design review"), not something to "fix" here by inventing a
 * last-write-wins-by-guessing scheme with no real data to base it on --
 * that would be worse than no scheme, because it would look principled
 * while still being wrong.
 *
 * A `putPosition` failure (still offline, a timeout, a genuine server
 * error) leaves the row exactly as it was -- `deleteRow` is only ever
 * called after a successful ack, so a transient failure can't lose a
 * queued write. The next trigger (another `sync` event, or the shell's
 * `message`) retries it.
 */
export async function replayOutbox(deps: ReplayDeps): Promise<ReplayResult[]> {
  const rows = await deps.listRows();
  const ordered = [...rows].sort((a, b) => a.queuedAt - b.queuedAt);
  const results: ReplayResult[] = [];
  for (const row of ordered) {
    try {
      await deps.putPosition(row.docId, row);
      await deps.deleteRow(row.docId);
      results.push({ docId: row.docId, ok: true });
    } catch {
      results.push({ docId: row.docId, ok: false });
    }
  }
  return results;
}
