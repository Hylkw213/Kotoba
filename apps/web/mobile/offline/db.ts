/**
 * IndexedDB wrapper for `kotoba-mobile` -- a thin shell over the browser's
 * `indexedDB` global (promise-ifying its callback-flavored API), per the
 * M7 plan's "Storage design". M7.2 created the database and its
 * `manifest` object store (keyed by `docId`); M7.3 (this file, now) adds
 * an `outbox` store for queued position writes -- see `openDb`'s
 * version-upgrade comment for how that addition is a clean, additive bump
 * rather than a rewrite, and `queue.ts` for the pure ordering/coalescing/
 * replay logic that sits on top of the CRUD helpers below.
 *
 * **The one rule every future caller of this module must follow, stated
 * here because it belongs with the store it governs, not buried in a
 * milestone doc**: when a book is downloaded (M7.4) or its manifest is
 * otherwise updated, always write the CACHE entry (via `caches.open(...)
 * .put(...)`) before the MANIFEST row that claims it's there. "Manifest
 * says downloaded, cache doesn't have it" is the harmful direction (a
 * person offline sees a book marked ready that 410s on every chunk); the
 * reverse -- cache has it, manifest hasn't caught up yet -- is merely a
 * redundant re-fetch next time something checks. This module doesn't (and
 * structurally can't) enforce the ordering itself, since caching and the
 * manifest write are two unrelated browser APIs called from two different
 * places in the download flow -- it's on every caller to get the order
 * right.
 *
 * Also per the plan: never trust `downloadState`/`verifiedAt` here as
 * ground truth for "is this chunk actually playable" -- Chrome can evict
 * the whole origin's storage bucket under pressure with no event this
 * layer can see. A manifest row is a RESUME HINT and a coverage-reporting
 * cache, not the source of truth; the source of truth is always
 * `Cache.match()` presence, checked fresh (M7.4's job).
 */

const DB_NAME = "kotoba-mobile";

/** Bumped by whichever milestone adds a store. `onupgradeneeded` below
 * switches on `event.oldVersion` so each version's `if` block runs
 * exactly once, in order, no matter which old version a given browser is
 * upgrading from (0 -> a fresh browser, 1 -> M7.2-only, 2 -> current) --
 * the standard IndexedDB upgrade idiom. M7.3 bumped this to `2` and added
 * the `if (oldVersion < 2)` block below; it deliberately does NOT touch
 * the `oldVersion < 1` block, and does NOT reset or recreate
 * `MANIFEST_STORE` (an upgrade transaction runs against the SAME
 * database -- an existing object store's data survives a version bump
 * untouched unless something explicitly deletes it). `db.test.ts` has the
 * proof: a browser already on version 1 upgrading straight to 2 keeps
 * every manifest row it had. */
const DB_VERSION = 2;

export const MANIFEST_STORE = "manifest";

/** One row per document with a locally-queued (not yet server-acked)
 * position write -- see `queue.ts`'s file comment and the plan's
 * "Storage design" ("coalesced to one row per document"). `keyPath:
 * "docId"` is what MAKES it coalesced: `putOutboxRow` is a `store.put`,
 * so a second write for the same doc always overwrites the first rather
 * than appending -- there is no id-generation path anywhere in this
 * module that could produce two rows for one `docId`. */
export const OUTBOX_STORE = "outbox";

/** One row per downloaded (or partially-downloaded -- see the plan's
 * "Partial books are first-class") book. Written by M7.4's download flow;
 * M7.2 only defines the shape and the store. Field names/purpose lifted
 * directly from the plan's "Storage design": */
export interface ManifestRecord {
  /** Primary key (this store's `keyPath`). */
  docId: string;
  /** The (engine, voice, speed) triple this download is FOR. A different
   * triple is a different download -- M7.4's job to decide what "stale"
   * means across a triple change, not this module's. */
  engineId: string;
  voiceId: string;
  speed: number;
  /** Chunk ids confirmed downloaded+verified so far, in no particular
   * order -- lets a resumed download skip work without re-deriving it
   * from `Cache.keys()` (an O(n) scan) every time. Per the module
   * docstring, this is a resume HINT, not proof -- M7.4 re-verifies
   * against `Cache.match()` before trusting it for playback/coverage
   * purposes. */
  chunkIdsDownloaded: string[];
  /** Denominator for progress/coverage display. */
  totalChunks: number;
  bytesDownloaded: number;
  downloadState: "idle" | "downloading" | "paused" | "complete" | "error";
  /** Hash of the `chunks.json` this download verified against (see the
   * plan's `audio_store.py:259`-style staleness check) -- null until at
   * least one chunk has been verified. A later re-extraction changing
   * this value is what "stale -- re-download when online" (per the plan)
   * detects. */
  chunksHash: string | null;
  /** True when a fresh `chunks.json` fetch (M7.4's `download.ts`) found a
   * DIFFERENT `chunksHash` than the one already-downloaded audio was
   * verified against, with at least one chunk already downloaded -- i.e.
   * a re-extraction happened server-side since this book was (partly)
   * downloaded. Per the plan's "Stale books prefer internal consistency
   * over freshness": when this is true, `download.ts` deliberately did
   * NOT overwrite the cached `text`/`chunks` JSON with the new content
   * (that would desync the reader's highlighting/seeking against the
   * OLD-boundary audio already on disk) -- it kept serving the cached
   * pair that matches the audio on hand and set this flag instead, purely
   * for the UI to surface ("stale -- re-download when online"). Added as
   * a plain new field on an EXISTING store's row shape -- IndexedDB
   * itself has no per-record schema to migrate; only a new STORE needs an
   * `onupgradeneeded` version bump (see `DB_VERSION`'s comment). Absent
   * (`undefined`) on a row written before this field existed, which every
   * reader must treat the same as `false`. */
  stale: boolean;
  /** epoch ms of the last successful verification pass, or null if never
   * verified. */
  verifiedAt: number | null;
  /** epoch ms of the last write to this row, for tie-breaking/debugging;
   * not used for staleness (that's `chunksHash`'s job). */
  updatedAt: number;
}

/** A locally-queued, not-yet-acked position write for one document.
 * Written by `sw.ts`'s `handlePosition` when the real `PUT
 * /api/docs/{id}/position` fails (network error/timeout -- see the
 * plan's non-negotiable #4); read back by `handleDoc`'s overlay (non-
 * negotiable #3) and by replay on reconnect (`queue.ts`'s
 * `replayOutbox`). */
export interface OutboxRecord {
  /** Primary key (this store's `keyPath`) -- see `OUTBOX_STORE`'s comment
   * for why this alone is what makes the store coalesce to one row per
   * doc. */
  docId: string;
  position_sentence_id: string | null;
  position_offset_s: number;
  /** epoch ms this row was last written. Diagnostic / replay-ordering
   * only (`queue.ts` replays in queued order for determinism) -- it is
   * NOT used to decide a conflict against anything server-side. See
   * `queue.ts`'s `replayOutbox` docstring for why: there is nothing
   * server-side to compare it against (`documents` has no
   * `position_updated_at`, and neither `PositionUpdate` nor `Document`
   * carries a timestamp), so this field can't and doesn't pretend to
   * resolve "did another device move further?". */
  queuedAt: number;
}

/**
 * Opens (creating/upgrading as needed) the `kotoba-mobile` database.
 * `idb` defaults to the real global but is an explicit parameter so
 * `db.test.ts` can hand it a hand-rolled fake `IDBFactory` -- jsdom (this
 * repo's test environment) does not implement IndexedDB at all, so
 * exercising this file under test always goes through a fake; see that
 * test file's fake for the (deliberately minimal, single-connection)
 * subset of the spec it implements.
 */
export function openDb(idb: IDBFactory = indexedDB): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = idb.open(DB_NAME, DB_VERSION);

    req.onupgradeneeded = (event) => {
      const db = req.result;
      const oldVersion = event.oldVersion;
      if (oldVersion < 1) {
        db.createObjectStore(MANIFEST_STORE, { keyPath: "docId" });
      }
      if (oldVersion < 2) {
        db.createObjectStore(OUTBOX_STORE, { keyPath: "docId" });
      }
    };

    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error("indexedDB.open failed"));
  });
}

/** Runs `fn` against a fresh transaction on `storeName` and resolves only
 * once that TRANSACTION completes (`tx.oncomplete`), not merely once
 * `fn`'s own request succeeds. This distinction is real: a `put` firing
 * `onsuccess` only means the browser accepted the write into the
 * transaction's queue, not that it's durably committed -- `oncomplete`
 * (or, on the sad path, `onerror`/`onabort`) is the actual durability
 * signal. Resolving early on `onsuccess` would let a caller believe a
 * manifest write landed when a subsequent same-transaction failure could
 * still abort it. */
function runInTx<T>(
  db: IDBDatabase,
  storeName: string,
  mode: IDBTransactionMode,
  fn: (store: IDBObjectStore) => IDBRequest<T>,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const tx = db.transaction(storeName, mode);
    const store = tx.objectStore(storeName);
    const req = fn(store);
    let result: T;
    req.onsuccess = () => {
      result = req.result;
    };
    req.onerror = () => reject(req.error ?? new Error("IDBRequest failed"));
    tx.oncomplete = () => resolve(result);
    tx.onerror = () => reject(tx.error ?? new Error("IDBTransaction failed"));
    tx.onabort = () => reject(tx.error ?? new Error("IDBTransaction aborted"));
  });
}

export function getManifest(db: IDBDatabase, docId: string): Promise<ManifestRecord | undefined> {
  return runInTx(db, MANIFEST_STORE, "readonly", (store) => store.get(docId));
}

export function listManifests(db: IDBDatabase): Promise<ManifestRecord[]> {
  return runInTx(db, MANIFEST_STORE, "readonly", (store) => store.getAll());
}

/** Replaces (or creates) the manifest row for `record.docId` wholesale --
 * callers own building the full `ManifestRecord` (there is no partial-
 * update helper here; M7.4's download loop already has the whole record
 * in hand at each checkpoint). Per the module docstring: call this AFTER
 * the corresponding `Cache.put()`(s), never before. */
export function putManifest(db: IDBDatabase, record: ManifestRecord): Promise<void> {
  return runInTx(db, MANIFEST_STORE, "readwrite", (store) => store.put(record)).then(() => undefined);
}

export function deleteManifest(db: IDBDatabase, docId: string): Promise<void> {
  return runInTx(db, MANIFEST_STORE, "readwrite", (store) => store.delete(docId)).then(() => undefined);
}

// --- outbox (M7.3) ---------------------------------------------------

export function getOutboxRow(db: IDBDatabase, docId: string): Promise<OutboxRecord | undefined> {
  return runInTx(db, OUTBOX_STORE, "readonly", (store) => store.get(docId));
}

export function listOutboxRows(db: IDBDatabase): Promise<OutboxRecord[]> {
  return runInTx(db, OUTBOX_STORE, "readonly", (store) => store.getAll());
}

/** Coalescing write -- see `OUTBOX_STORE`'s comment. Callers (`queue.ts`'s
 * `enqueuePosition`, via `sw.ts`'s `handlePosition`) always pass the
 * whole row; there is no partial-update variant, same as `putManifest`. */
export function putOutboxRow(db: IDBDatabase, record: OutboxRecord): Promise<void> {
  return runInTx(db, OUTBOX_STORE, "readwrite", (store) => store.put(record)).then(() => undefined);
}

/** Called once a queued write is superseded: either a fresh successful
 * `PUT` for the same doc landed (`handlePosition`'s success path), or
 * replay on reconnect got an ack for it (`queue.ts`'s `replayOutbox`). */
export function deleteOutboxRow(db: IDBDatabase, docId: string): Promise<void> {
  return runInTx(db, OUTBOX_STORE, "readwrite", (store) => store.delete(docId)).then(() => undefined);
}
