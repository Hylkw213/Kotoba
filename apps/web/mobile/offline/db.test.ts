/**
 * jsdom (this repo's test environment) does not implement IndexedDB at
 * all (`typeof indexedDB === "undefined"` under both jsdom and plain
 * Node) -- there's no `fake-indexeddb`-style dependency in this package
 * either (`apps/web/package.json` is outside M7.2's ownership, so one
 * can't be added just for this file). So: a small, deliberately minimal
 * hand-rolled fake of the exact IndexedDB surface `db.ts` actually uses
 * (`open`/`onupgradeneeded`/`transaction`/`objectStore`/`get`/`put`/
 * `delete`/`getAll`), in the same spirit as `api/sse.test.ts`'s
 * `FakeEventSource` -- assign a fake to `globalThis`/pass it explicitly,
 * don't reach for a real browser API that isn't there. It is NOT a full
 * IndexedDB spec implementation (no indexes, no cursors, no multi-request
 * transaction interleaving) -- only what `db.ts` exercises today.
 */
import { beforeEach, describe, expect, it } from "vitest";
import {
  deleteManifest,
  deleteOutboxRow,
  getManifest,
  getOutboxRow,
  listManifests,
  listOutboxRows,
  MANIFEST_STORE,
  openDb,
  OUTBOX_STORE,
  putManifest,
  putOutboxRow,
  type ManifestRecord,
  type OutboxRecord,
} from "./db";

// ---- Minimal fake IndexedDB --------------------------------------------

class FakeIDBRequest<T = unknown> {
  result: T = undefined as T;
  error: Error | null = null;
  onsuccess: (() => void) | null = null;
  onerror: (() => void) | null = null;

  _succeed(result: T): void {
    this.result = result;
    queueMicrotask(() => this.onsuccess?.());
  }

  _fail(error: Error): void {
    this.error = error;
    queueMicrotask(() => this.onerror?.());
  }
}

class FakeIDBOpenRequest extends FakeIDBRequest<FakeIDBDatabase> {
  onupgradeneeded: ((event: { oldVersion: number; newVersion: number }) => void) | null = null;
}

interface StoreRecord {
  keyPath: string;
  data: Map<unknown, unknown>;
}

class FakeObjectStore {
  constructor(
    private readonly store: StoreRecord,
    private readonly tx: FakeIDBTransaction,
  ) {}

  get(key: unknown): FakeIDBRequest {
    const req = new FakeIDBRequest();
    this.tx._track(req, () => this.store.data.get(key));
    return req;
  }

  getAll(): FakeIDBRequest {
    const req = new FakeIDBRequest();
    this.tx._track(req, () => [...this.store.data.values()]);
    return req;
  }

  put(value: Record<string, unknown>): FakeIDBRequest {
    const req = new FakeIDBRequest();
    const key = value[this.store.keyPath];
    this.tx._track(req, () => {
      this.store.data.set(key, value);
      return key;
    });
    return req;
  }

  delete(key: unknown): FakeIDBRequest {
    const req = new FakeIDBRequest();
    this.tx._track(req, () => {
      this.store.data.delete(key);
      return undefined;
    });
    return req;
  }
}

class FakeIDBTransaction {
  oncomplete: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onabort: (() => void) | null = null;
  error: Error | null = null;

  constructor(private readonly db: FakeIDBDatabase) {}

  objectStore(name: string): FakeObjectStore {
    const store = this.db._stores.get(name);
    if (!store) throw new Error(`FakeIDBTransaction: no such store ${name}`);
    return new FakeObjectStore(store, this);
  }

  /** Runs `work` (a synchronous store operation) on a microtask, matching
   * real IndexedDB's "request completes asynchronously, transaction
   * auto-completes once its requests are done" shape closely enough for
   * `db.ts`'s one-request-per-transaction usage pattern. */
  _track<T>(req: FakeIDBRequest<T>, work: () => T): void {
    queueMicrotask(() => {
      let result: T;
      try {
        result = work();
      } catch (err) {
        req._fail(err as Error);
        queueMicrotask(() => this.onerror?.());
        return;
      }
      req._succeed(result);
      queueMicrotask(() => this.oncomplete?.());
    });
  }
}

class FakeIDBDatabase {
  objectStoreNames = {
    contains: (name: string): boolean => this._stores.has(name),
  };

  constructor(
    public readonly name: string,
    public readonly _stores: Map<string, StoreRecord>,
  ) {}

  createObjectStore(name: string, options: { keyPath: string }): void {
    this._stores.set(name, { keyPath: options.keyPath, data: new Map() });
  }

  transaction(_storeNames: string | string[], _mode: string): FakeIDBTransaction {
    return new FakeIDBTransaction(this);
  }
}

class FakeIDBFactory {
  private readonly databases = new Map<string, { version: number; stores: Map<string, StoreRecord> }>();

  open(name: string, version: number): FakeIDBOpenRequest {
    const req = new FakeIDBOpenRequest();
    queueMicrotask(() => {
      let record = this.databases.get(name);
      const oldVersion = record?.version ?? 0;
      if (!record) {
        record = { version, stores: new Map() };
        this.databases.set(name, record);
      }
      const db = new FakeIDBDatabase(name, record.stores);
      record.version = version;
      // Real IndexedDB has `request.result` already pointing at the (in
      // versionchange-transaction) database by the time `onupgradeneeded`
      // fires -- `db.ts`'s own upgrade callback relies on exactly that
      // (`const db = req.result;`). Set it directly here, BEFORE invoking
      // the callback, rather than only via `_succeed` below (which would
      // set it one microtask too late for `onupgradeneeded` to see it).
      req.result = db;
      if (version > oldVersion) {
        req.onupgradeneeded?.({ oldVersion, newVersion: version });
      }
      req._succeed(db);
    });
    return req;
  }
}

// ---- Tests --------------------------------------------------------------

function makeRecord(overrides: Partial<ManifestRecord> = {}): ManifestRecord {
  return {
    docId: "doc-1",
    engineId: "kokoro",
    voiceId: "af_heart",
    speed: 1.0,
    chunkIdsDownloaded: [],
    totalChunks: 10,
    bytesDownloaded: 0,
    downloadState: "idle",
    chunksHash: null,
    stale: false,
    verifiedAt: null,
    updatedAt: Date.now(),
    ...overrides,
  };
}

function makeOutboxRecord(overrides: Partial<OutboxRecord> = {}): OutboxRecord {
  return {
    docId: "doc-1",
    position_sentence_id: "s-1",
    position_offset_s: 12.5,
    queuedAt: Date.now(),
    ...overrides,
  };
}

describe("db.ts (against the hand-rolled fake IndexedDB)", () => {
  let idb: FakeIDBFactory;

  beforeEach(() => {
    idb = new FakeIDBFactory();
  });

  it("openDb creates the manifest AND outbox object stores on a fresh (first-ever) open", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    expect(db.objectStoreNames.contains(MANIFEST_STORE)).toBe(true);
    expect(db.objectStoreNames.contains(OUTBOX_STORE)).toBe(true);
  });

  it("put then get round-trips a manifest record", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    const record = makeRecord();
    await putManifest(db, record);
    const fetched = await getManifest(db, "doc-1");
    expect(fetched).toEqual(record);
  });

  it("get returns undefined for a docId that was never written", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    expect(await getManifest(db, "nope")).toBeUndefined();
  });

  it("put replaces an existing record wholesale (same docId)", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    await putManifest(db, makeRecord({ downloadState: "downloading", bytesDownloaded: 100 }));
    await putManifest(db, makeRecord({ downloadState: "complete", bytesDownloaded: 5000 }));
    const fetched = await getManifest(db, "doc-1");
    expect(fetched?.downloadState).toBe("complete");
    expect(fetched?.bytesDownloaded).toBe(5000);
  });

  it("delete removes a manifest record", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    await putManifest(db, makeRecord());
    await deleteManifest(db, "doc-1");
    expect(await getManifest(db, "doc-1")).toBeUndefined();
  });

  it("listManifests returns every stored record", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    await putManifest(db, makeRecord({ docId: "doc-1" }));
    await putManifest(db, makeRecord({ docId: "doc-2" }));
    const all = await listManifests(db);
    expect(all.map((r) => r.docId).sort()).toEqual(["doc-1", "doc-2"]);
  });

  it("reopening the SAME database name preserves previously written data", async () => {
    const db1 = await openDb(idb as unknown as IDBFactory);
    await putManifest(db1, makeRecord({ docId: "doc-1" }));

    const db2 = await openDb(idb as unknown as IDBFactory);
    expect(await getManifest(db2, "doc-1")).toBeTruthy();
  });

  // The forward-compatibility property M7.3 depends on: bumping
  // `DB_VERSION` and adding a NEW store in `onupgradeneeded` must not
  // disturb the existing `manifest` store's data. This used to be a
  // hand-simulated stand-in for a migration that didn't exist yet
  // (`db.ts`'s `openDb` was pinned to version 1); now that `DB_VERSION`
  // is really 2, this exercises the REAL `openDb`/`onupgradeneeded`
  // against a database seeded to look like a browser that already
  // installed the M7.2 (version-1, manifest-only) build -- i.e. exactly
  // the upgrade path a real phone takes across this deploy.
  it("a real version bump from 1 (M7.2) to 2 (M7.3) adds the outbox store without disturbing existing manifest data", async () => {
    // Seed a version-1 database directly against the fake factory
    // (bypassing `openDb`, which only ever requests the CURRENT
    // `DB_VERSION`) with one manifest row, matching what a phone that
    // installed before M7.3 shipped would already have on disk.
    const seeded = await new Promise<FakeIDBDatabase>((resolve, reject) => {
      const req = idb.open("kotoba-mobile", 1);
      req.onupgradeneeded = (event) => {
        expect(event.oldVersion).toBe(0);
        const db = req.result;
        db.createObjectStore(MANIFEST_STORE, { keyPath: "docId" });
      };
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    });
    await putManifest(seeded as unknown as IDBDatabase, makeRecord({ docId: "doc-1" }));

    // Now open for real, through `db.ts`'s actual `openDb` -- this is the
    // REAL upgrade path, at the REAL current `DB_VERSION`, not a
    // hand-simulated stand-in.
    const upgraded = await openDb(idb as unknown as IDBFactory);

    expect(upgraded.objectStoreNames.contains(OUTBOX_STORE)).toBe(true);
    expect(upgraded.objectStoreNames.contains(MANIFEST_STORE)).toBe(true);
    // And the manifest row written before the bump is still there.
    const stillThere = await getManifest(upgraded, "doc-1");
    expect(stillThere?.docId).toBe("doc-1");
  });
});

describe("db.ts outbox store (M7.3)", () => {
  let idb: FakeIDBFactory;

  beforeEach(() => {
    idb = new FakeIDBFactory();
  });

  it("put then get round-trips an outbox row", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    const record = makeOutboxRecord();
    await putOutboxRow(db, record);
    expect(await getOutboxRow(db, "doc-1")).toEqual(record);
  });

  it("get returns undefined for a docId with no queued row", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    expect(await getOutboxRow(db, "nope")).toBeUndefined();
  });

  // The coalescing property at the storage layer: `keyPath: "docId"`
  // means a second `put` for the same doc REPLACES the row rather than
  // adding a second one -- see `OUTBOX_STORE`'s comment in `db.ts`. This
  // is the same property `queue.test.ts` proves at the pure-core level;
  // this test proves the real IndexedDB-backed store actually has it too.
  it("put replaces an existing outbox row wholesale (same docId) -- proves coalescing at the storage layer", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    await putOutboxRow(db, makeOutboxRecord({ position_sentence_id: "s-1", position_offset_s: 1 }));
    await putOutboxRow(db, makeOutboxRecord({ position_sentence_id: "s-9", position_offset_s: 99 }));
    const rows = await listOutboxRows(db);
    expect(rows).toHaveLength(1);
    expect(rows[0].position_sentence_id).toBe("s-9");
    expect(rows[0].position_offset_s).toBe(99);
  });

  it("delete removes an outbox row", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    await putOutboxRow(db, makeOutboxRecord());
    await deleteOutboxRow(db, "doc-1");
    expect(await getOutboxRow(db, "doc-1")).toBeUndefined();
  });

  it("listOutboxRows returns every queued row, one per doc", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    await putOutboxRow(db, makeOutboxRecord({ docId: "doc-1" }));
    await putOutboxRow(db, makeOutboxRecord({ docId: "doc-2" }));
    const all = await listOutboxRows(db);
    expect(all.map((r) => r.docId).sort()).toEqual(["doc-1", "doc-2"]);
  });

  it("the outbox store is independent of the manifest store (same docId, both present)", async () => {
    const db = await openDb(idb as unknown as IDBFactory);
    await putManifest(db, makeRecord({ docId: "doc-1", downloadState: "complete" }));
    await putOutboxRow(db, makeOutboxRecord({ docId: "doc-1" }));
    expect((await getManifest(db, "doc-1"))?.downloadState).toBe("complete");
    expect((await getOutboxRow(db, "doc-1"))?.docId).toBe("doc-1");
    await deleteOutboxRow(db, "doc-1");
    // Deleting the outbox row must not touch the manifest row.
    expect((await getManifest(db, "doc-1"))?.downloadState).toBe("complete");
  });
});
