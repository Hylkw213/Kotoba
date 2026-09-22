/**
 * `sw.ts` references service-worker-only globals (`self`, `caches`) and a
 * build-time `define`-inlined `__BUILD_ID__` that only exists in the
 * SW's own separate Vite build (`vite.config.ts`, `mode === "sw"`) -- none
 * of which exist under plain vitest/jsdom. Per `boundary.test.ts`'s own
 * comment, importing this module at all requires faking every one of
 * those first. This file does exactly that -- hand-rolled fakes for
 * `self` (capturing `addEventListener` registrations instead of real
 * event dispatch) and `caches` (an in-memory `CacheStorage`), assigned to
 * `globalThis` before a fresh dynamic import, matching this repo's
 * existing pattern for faking browser APIs (`api/sse.test.ts`'s
 * `FakeEventSource`; `store/reader.test.ts`'s `globalThis.fetch`
 * reassignment).
 *
 * Routing DECISIONS (which URL gets which strategy) are `routes.test.ts`'s
 * job, exhaustively, with no browser faking needed at all -- that's the
 * whole point of `routes.ts` being pure. This file only exercises the
 * EXECUTION side: does each strategy actually read/write the right cache,
 * does the SW lifecycle wire together correctly, and -- the one
 * genuinely load-bearing integration test here -- does the `activate`
 * sweep really leave a `book-*` cache alone.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { getOutboxRow, listOutboxRows, openDb, putOutboxRow } from "./offline/db";
import { NETWORK_TIMEOUT_MS } from "./offline/routes";

const ORIGIN = "https://build-host.example.ts.net";
const BUILD_ID = "test-build-1";

// ---- Minimal fake Cache Storage ------------------------------------------

class FakeCache {
  private readonly store = new Map<string, Response>();

  async match(request: Request | string): Promise<Response | undefined> {
    const res = this.store.get(keyFor(request));
    return res ? res.clone() : undefined;
  }

  async put(request: Request | string, response: Response): Promise<void> {
    this.store.set(keyFor(request), response);
  }

  async delete(request: Request | string): Promise<boolean> {
    return this.store.delete(keyFor(request));
  }
}

function keyFor(request: Request | string): string {
  return typeof request === "string" ? new URL(request, ORIGIN).toString() : request.url;
}

class FakeCacheStorage {
  readonly caches = new Map<string, FakeCache>();

  async open(name: string): Promise<FakeCache> {
    let c = this.caches.get(name);
    if (!c) {
      c = new FakeCache();
      this.caches.set(name, c);
    }
    return c;
  }

  async keys(): Promise<string[]> {
    return [...this.caches.keys()];
  }

  async delete(name: string): Promise<boolean> {
    return this.caches.delete(name);
  }
}

// ---- Minimal fake IndexedDB ------------------------------------------------
// Trimmed to the exact surface `db.ts` exercises (open/onupgradeneeded/
// transaction/objectStore/get/put/delete/getAll) -- same spirit and the
// same shape as `db.test.ts`'s own fake (see that file's comment for why
// there's no shared dependency: this repo hand-rolls one fake per file
// rather than adding an IndexedDB polyfill dependency). Duplicated rather
// than imported from `db.test.ts` because that file exports nothing --
// each fake-heavy test file owns its own, matching this file's existing
// `FakeCache`/`FakeCacheStorage` above. **The one historical trap**: `req
// .result` MUST be set before `onupgradeneeded` fires, because `db.ts`
// reads it inside that callback (`const db = req.result`) -- getting this
// backwards makes every test that opens the database hang for 5s instead
// of failing (this already cost a debugging cycle once, per `db.test.ts`).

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

interface FakeStoreRecord {
  keyPath: string;
  data: Map<unknown, unknown>;
}

class FakeIDBObjectStore {
  constructor(
    private readonly store: FakeStoreRecord,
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

  objectStore(name: string): FakeIDBObjectStore {
    const store = this.db._stores.get(name);
    if (!store) throw new Error(`FakeIDBTransaction: no such store ${name}`);
    return new FakeIDBObjectStore(store, this);
  }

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
    public readonly _stores: Map<string, FakeStoreRecord>,
  ) {}

  createObjectStore(name: string, options: { keyPath: string }): void {
    this._stores.set(name, { keyPath: options.keyPath, data: new Map() });
  }

  transaction(_storeNames: string | string[], _mode: string): FakeIDBTransaction {
    return new FakeIDBTransaction(this);
  }
}

class FakeIDBFactory {
  private readonly databases = new Map<string, { version: number; stores: Map<string, FakeStoreRecord> }>();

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
      req.result = db; // MUST happen before onupgradeneeded -- see file comment.
      if (version > oldVersion) {
        req.onupgradeneeded?.({ oldVersion, newVersion: version });
      }
      req._succeed(db);
    });
    return req;
  }
}

// ---- Minimal fake ServiceWorkerGlobalScope -------------------------------

type Listener = (event: any) => void;

function makeFakeSelf(): { fakeSelf: any; listeners: Record<string, Listener> } {
  const listeners: Record<string, Listener> = {};
  const fakeSelf = {
    addEventListener: (type: string, handler: Listener) => {
      listeners[type] = handler;
    },
    skipWaiting: vi.fn(async () => {}),
    clients: { claim: vi.fn(async () => {}) },
    registration: { active: null as unknown },
    location: { origin: ORIGIN },
  };
  return { fakeSelf, listeners };
}

function fakeFetchEvent(request: Request): { request: Request; respondWith: ReturnType<typeof vi.fn>; waitUntil: ReturnType<typeof vi.fn> } {
  return { request, respondWith: vi.fn(), waitUntil: vi.fn() };
}

function fakeLifecycleEvent(): { waitUntil: ReturnType<typeof vi.fn> } {
  return { waitUntil: vi.fn() };
}

function fakeMessageEvent(data: unknown): { data: unknown; waitUntil: ReturnType<typeof vi.fn> } {
  return { data, waitUntil: vi.fn() };
}

function fakeSyncEvent(tag: string): { tag: string; waitUntil: ReturnType<typeof vi.fn> } {
  return { tag, waitUntil: vi.fn() };
}

// ---- Test setup -----------------------------------------------------------

// `mobile/tsconfig.json`'s `lib` includes `"WebWorker"` (alongside `"DOM"`)
// specifically so this import type-checks `sw.ts` properly -- see that
// config's comment. `sw.ts` itself stays excluded from `include` there
// (it's only reachable transitively, through this one import), and
// `mobile/tsconfig.sw.json` remains the narrower, authoritative gate for
// `sw.ts`'s own source.
let sw: typeof import("./sw");
let listeners: Record<string, Listener>;
let fakeCaches: FakeCacheStorage;
let fakeIdb: FakeIDBFactory;

beforeEach(async () => {
  vi.resetModules();
  fakeCaches = new FakeCacheStorage();
  (globalThis as any).caches = fakeCaches;
  (globalThis as any).__BUILD_ID__ = BUILD_ID;
  fakeIdb = new FakeIDBFactory();
  (globalThis as any).indexedDB = fakeIdb;
  const made = makeFakeSelf();
  (globalThis as any).self = made.fakeSelf;
  listeners = made.listeners;
  sw = await import("./sw");
});

afterEach(() => {
  delete (globalThis as any).caches;
  delete (globalThis as any).self;
  delete (globalThis as any).__BUILD_ID__;
  delete (globalThis as any).indexedDB;
  vi.useRealTimers();
});

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

// ---- Lifecycle: install / activate ----------------------------------------

describe("install / activate", () => {
  it("precaches index.html and its referenced /assets/* on install, then skipWaiting unconditionally", async () => {
    const html = `<html><script type="module" src="/assets/index-abc.js"></script><link rel="stylesheet" href="/assets/index-abc.css"></html>`;
    (globalThis as any).fetch = vi.fn(async (url: string) => {
      if (url === "/index.html") return new Response(html, { status: 200 });
      return new Response("", { status: 200 });
    });

    const event = fakeLifecycleEvent();
    listeners.install(event);
    expect(event.waitUntil).toHaveBeenCalledTimes(1);
    await event.waitUntil.mock.calls[0][0];

    const shellCache = await fakeCaches.open(`shell-v${BUILD_ID}`);
    expect(await shellCache.match("/index.html")).toBeTruthy();
    expect(await shellCache.match("/assets/index-abc.js")).toBeTruthy();
    expect(await shellCache.match("/assets/index-abc.css")).toBeTruthy();

    // `registration.active` was null (first install) -- skipWaiting must
    // have been called so the very first visit is also the controlling one.
    expect((globalThis as any).self.skipWaiting).toHaveBeenCalled();
  });

  it("still calls skipWaiting when a worker is already active -- every deploy activates immediately now, not just the first install", async () => {
    (globalThis as any).self.registration.active = {}; // some existing controller
    (globalThis as any).fetch = vi.fn(async () => new Response("<html></html>", { status: 200 }));

    const event = fakeLifecycleEvent();
    listeners.install(event);
    await event.waitUntil.mock.calls[0][0];

    expect((globalThis as any).self.skipWaiting).toHaveBeenCalled();
  });

  it("activate deletes stale shell-* caches but leaves book-* caches (and the current shell cache) untouched", async () => {
    // Pre-populate exactly the cache landscape a real deploy would leave
    // behind: an old shell build, the current one, and two downloaded
    // books' caches -- this is the DoD-mandated proof that the sweep is
    // structurally incapable of eating a `book-*` cache.
    await fakeCaches.open("shell-vOLD-BUILD");
    await fakeCaches.open(`shell-v${BUILD_ID}`);
    const bookCache = await fakeCaches.open("book-doc-1");
    await bookCache.put("/api/docs/doc-1/text", jsonResponse({ text: "hello" }));
    const bookAudioCache = await fakeCaches.open("book-doc-1-audio");
    await bookAudioCache.put(
      "/api/docs/doc-1/audio/chunk-1.opus?e=kokoro&v=af_heart&s=1.0",
      new Response("audio-bytes"),
    );

    const event = fakeLifecycleEvent();
    listeners.activate(event);
    await event.waitUntil.mock.calls[0][0];

    const remaining = new Set(await fakeCaches.keys());
    expect(remaining.has("shell-vOLD-BUILD")).toBe(false);
    expect(remaining.has(`shell-v${BUILD_ID}`)).toBe(true);
    expect(remaining.has("book-doc-1")).toBe(true);
    expect(remaining.has("book-doc-1-audio")).toBe(true);

    // Not just the cache NAME survived -- its actual contents did too.
    const survivingBookCache = await fakeCaches.open("book-doc-1");
    expect(await survivingBookCache.match("/api/docs/doc-1/text")).toBeTruthy();

    expect((globalThis as any).self.clients.claim).toHaveBeenCalled();
  });

  it("activate is a no-op sweep-wise when there is no stale shell cache", async () => {
    await fakeCaches.open(`shell-v${BUILD_ID}`);
    await fakeCaches.open("book-doc-9");

    const event = fakeLifecycleEvent();
    listeners.activate(event);
    await event.waitUntil.mock.calls[0][0];

    expect(new Set(await fakeCaches.keys())).toEqual(new Set([`shell-v${BUILD_ID}`, "book-doc-9"]));
  });
});

// ---- fetch dispatch: bypass rows never call respondWith --------------------

describe("fetch listener: bypass rows", () => {
  it.each([
    ["cross-origin", new Request("https://evil.example/api/docs/doc-1")],
    ["SSE", new Request(`${ORIGIN}/api/events`, { headers: { accept: "text/event-stream" } })],
    // PUT .../position is now intercepted (M7.3, see below) -- a mutating
    // request that's still an untouched bypass is any OTHER mutation, or
    // any OTHER method to this same position path.
    ["mutating same-origin request", new Request(`${ORIGIN}/api/docs/doc-1/settings`, { method: "PATCH", body: "{}" })],
    ["POST to the position path (only PUT is intercepted)", new Request(`${ORIGIN}/api/docs/doc-1/position`, { method: "POST", body: "{}" })],
    ["uncategorized GET", new Request(`${ORIGIN}/api/settings`)],
  ])("%s: fetch listener does not call event.respondWith at all", (_label, request) => {
    const event = fakeFetchEvent(request);
    listeners.fetch(event);
    expect(event.respondWith).not.toHaveBeenCalled();
  });

  it("a PUT to /api/docs/{id}/position DOES get intercepted (respondWith called) -- M7.3", () => {
    const request = new Request(`${ORIGIN}/api/docs/doc-1/position`, { method: "PUT", body: "{}" });
    const event = fakeFetchEvent(request);
    listeners.fetch(event);
    expect(event.respondWith).toHaveBeenCalledTimes(1);
  });

  it("a navigation request DOES get intercepted (respondWith called)", () => {
    // The Fetch API's `Request` constructor rejects `mode: "navigate"` in
    // `RequestInit` outright (it's spec-reserved for the browser's own
    // navigation machinery, never constructible by page/SW script) -- so
    // a real navigation request is faked by overriding the read-only
    // `mode` getter on an ordinary `Request` instance, exactly as a real
    // browser-issued navigation `Request` would report it.
    const navRequest = new Request(`${ORIGIN}/`);
    Object.defineProperty(navRequest, "mode", { value: "navigate" });
    const navEvent = fakeFetchEvent(navRequest);
    listeners.fetch(navEvent);
    expect(navEvent.respondWith).toHaveBeenCalledTimes(1);
  });
});

// ---- Exported strategy executors -------------------------------------------

describe("handleNavigate", () => {
  // This handler is why a device can open the app with the radio off, and
  // it is also where a real phone got a BLANK PAGE twice: every build
  // emits new hashed asset names and deletes the old ones, so an
  // unconditionally cache-first navigation kept serving an older
  // index.html whose <script> pointed at an asset that no longer existed.
  // Network-first while online is what keeps the HTML and the asset
  // hashes it names from coming from different generations.
  const setOnline = (v: boolean) =>
    Object.defineProperty(globalThis.navigator, "onLine", { value: v, configurable: true });

  it("serves the network while online and refreshes the cached shell", async () => {
    setOnline(true);
    const cache = await fakeCaches.open(`shell-v${BUILD_ID}`);
    await cache.put("/index.html", new Response("<html>stale</html>", { status: 200 }));
    (globalThis as any).fetch = vi.fn(async () => new Response("<html>fresh</html>", { status: 200 }));

    const res = await sw.handleNavigate();
    expect(await res.text()).toContain("fresh");
    // the cached copy is now the same generation as the live assets
    expect(await (await cache.match("/index.html"))!.text()).toContain("fresh");
  });

  it("serves the cached shell WITHOUT touching the network when the device knows it is offline", async () => {
    setOnline(false);
    const cache = await fakeCaches.open(`shell-v${BUILD_ID}`);
    await cache.put("/index.html", new Response("<html>cached</html>", { status: 200 }));
    (globalThis as any).fetch = vi.fn(async () => {
      throw new Error("must not be called -- offline must not wait on a timeout");
    });

    const res = await sw.handleNavigate();
    expect(await res.text()).toContain("cached");
    expect((globalThis as any).fetch).not.toHaveBeenCalled();
  });

  it("falls back to the cached shell when online but the network fails or hangs", async () => {
    setOnline(true);
    const cache = await fakeCaches.open(`shell-v${BUILD_ID}`);
    await cache.put("/index.html", new Response("<html>cached</html>", { status: 200 }));
    (globalThis as any).fetch = vi.fn(async () => {
      throw new Error("tailscale up, no route");
    });

    const res = await sw.handleNavigate();
    expect(await res.text()).toContain("cached");
  });
});

describe("handleAudio", () => {
  it("serves the cached response for a hit, keyed on the full URL including query", async () => {
    const url = `${ORIGIN}/api/docs/doc-1/audio/chunk-1.opus?e=kokoro&v=af_heart&s=1.0`;
    const cache = await fakeCaches.open("book-doc-1-audio");
    await cache.put(url, new Response("opus-bytes", { status: 200 }));

    const res = await sw.handleAudio(new Request(url), "doc-1");
    expect(res.status).toBe(200);
    expect(await res.text()).toBe("opus-bytes");
  });

  // A cache miss is NOT automatically "offline". The installed shell has
  // to stay usable for the ~57 books of a library the user hasn't taken
  // offline, so a miss tries the network first and only synthesizes the
  // 410 when that genuinely fails. An earlier revision answered every
  // miss with the 410, which made the installed shell
  // downloaded-books-only even on a perfect connection -- caught by
  // driving the deployed app in a real mobile browser, not by any test.
  it("falls through to the network on a miss while online, and does not cache the result", async () => {
    const url = `${ORIGIN}/api/docs/doc-1/audio/chunk-missing.opus?e=kokoro&v=af_heart&s=1.0`;
    (globalThis as any).fetch = vi.fn(async () => new Response("live-opus", { status: 200 }));

    const res = await sw.handleAudio(new Request(url), "doc-1");
    expect(res.status).toBe(200);
    expect(await res.text()).toBe("live-opus");
    expect((globalThis as any).fetch).toHaveBeenCalled();

    // download.ts owns every write to book-*-audio, so coverage stays
    // honest -- a chunk merely played once must not count as downloaded.
    const cache = await fakeCaches.open("book-doc-1-audio");
    expect(await cache.match(url)).toBeUndefined();
  });

  it("synthesizes a 410 with the offline-distinguishable body when the network FAILS -- never a network error, never 404", async () => {
    (globalThis as any).fetch = vi.fn(async () => {
      throw new Error("offline");
    });
    const url = `${ORIGIN}/api/docs/doc-1/audio/chunk-missing.opus?e=kokoro&v=af_heart&s=1.0`;
    const res = await sw.handleAudio(new Request(url), "doc-1");
    expect(res.status).toBe(410);
    const body = await res.json();
    expect(body.status).toBe("failed");
    expect(body.error).toContain("offline");
  });

  it("a different (e,v,s) query for the same chunk id is a separate cache entry", async () => {
    const cache = await fakeCaches.open("book-doc-1-audio");
    await cache.put(`${ORIGIN}/api/docs/doc-1/audio/chunk-1.opus?e=kokoro&v=af_heart&s=1.0`, new Response("v1"));
    // A second voice was never downloaded -- must 410, not accidentally
    // hit the first voice's cache entry.
    (globalThis as any).fetch = vi.fn(async () => {
      throw new Error("offline");
    });
    const res = await sw.handleAudio(
      new Request(`${ORIGIN}/api/docs/doc-1/audio/chunk-1.opus?e=kokoro&v=bf_other&s=1.0`),
      "doc-1",
    );
    expect(res.status).toBe(410);
  });
});

describe("handleBookJson", () => {
  it("serves cached /text or /chunks on a hit", async () => {
    const cache = await fakeCaches.open("book-doc-1");
    const url = `${ORIGIN}/api/docs/doc-1/text`;
    await cache.put(url, jsonResponse({ text: "hi" }));
    const res = await sw.handleBookJson(new Request(url), "doc-1", "text");
    expect(res.status).toBe(200);
  });

  it("falls through to the network on a miss while online, so an undownloaded book still opens", async () => {
    (globalThis as any).fetch = vi.fn(async () => new Response('{"blocks":[]}', { status: 200 }));
    const res = await sw.handleBookJson(new Request(`${ORIGIN}/api/docs/doc-1/chunks`), "doc-1", "chunks");
    expect(res.status).toBe(200);
    expect((globalThis as any).fetch).toHaveBeenCalled();

    // Verified against the deployed app in a real mobile browser: with
    // this cache-only, /text and /chunks 404'd for every book the user
    // had not downloaded, and the reader showed a misleading
    // "Extracting..." for a document that was actually `ready`.
    const cache = await fakeCaches.open("book-doc-1");
    expect(await cache.match(`${ORIGIN}/api/docs/doc-1/chunks`)).toBeUndefined();
  });

  it("synthesizes a 404 JSON body when the network FAILS", async () => {
    (globalThis as any).fetch = vi.fn(async () => {
      throw new Error("offline");
    });
    const res = await sw.handleBookJson(new Request(`${ORIGIN}/api/docs/doc-1/chunks`), "doc-1", "chunks");
    expect(res.status).toBe(404);
    const body = await res.json();
    expect(typeof body.detail).toBe("string");
  });
});

describe("handleDocsList", () => {
  // Offline the library used to render "No documents yet. Upload from the
  // desktop app to get started." -- wrong, and useless on a plane where
  // books ARE downloaded. Observed by cutting the network in a real
  // browser, not by any unit test.
  it("serves the network and caches it while online", async () => {
    (globalThis as any).fetch = vi.fn(async () => new Response('[{"id":"doc-1"}]', { status: 200 }));
    const req = new Request(`${ORIGIN}/api/docs`);
    const res = await sw.handleDocsList(req);
    expect(res.status).toBe(200);
    const cache = await fakeCaches.open("library-v1");
    expect(await cache.match(req)).not.toBeUndefined();
  });

  it("falls back to the cached snapshot when the network fails", async () => {
    const req = new Request(`${ORIGIN}/api/docs`);
    const cache = await fakeCaches.open("library-v1");
    await cache.put(req, new Response('[{"id":"doc-cached"}]', { status: 200 }));
    (globalThis as any).fetch = vi.fn(async () => {
      throw new Error("offline");
    });
    const res = await sw.handleDocsList(req);
    expect(res.status).toBe(200);
    expect(await res.text()).toContain("doc-cached");
  });

  it("rejects when offline with nothing cached, rather than faking an empty library", async () => {
    (globalThis as any).fetch = vi.fn(async () => {
      throw new Error("offline");
    });
    await expect(sw.handleDocsList(new Request(`${ORIGIN}/api/docs`))).rejects.toThrow();
  });
});

describe("handleBookAsset", () => {
  it("serves the cached cover/image on a hit", async () => {
    const cache = await fakeCaches.open("book-doc-1");
    const url = `${ORIGIN}/api/docs/doc-1/cover`;
    await cache.put(url, new Response("png-bytes"));
    const res = await sw.handleBookAsset(new Request(url), "doc-1");
    expect(await res.text()).toBe("png-bytes");
  });

  it("falls through to a genuine network fetch on a miss, with no synthesized response", async () => {
    (globalThis as any).fetch = vi.fn(async () => new Response("live-png-bytes", { status: 200 }));
    const url = `${ORIGIN}/api/docs/doc-1/cover`;
    const res = await sw.handleBookAsset(new Request(url), "doc-1");
    expect(await res.text()).toBe("live-png-bytes");
    expect((globalThis as any).fetch).toHaveBeenCalledTimes(1);
  });

  it("does NOT opportunistically write the network fallback into the cache (that's M7.4's job)", async () => {
    (globalThis as any).fetch = vi.fn(async () => new Response("live", { status: 200 }));
    const url = `${ORIGIN}/api/docs/doc-1/images/fig-1.png`;
    await sw.handleBookAsset(new Request(url), "doc-1");
    const cache = await fakeCaches.open("book-doc-1");
    expect(await cache.match(url)).toBeUndefined();
  });
});

describe("handleShellAsset", () => {
  it("serves a cached hashed asset from the shell cache", async () => {
    const cache = await fakeCaches.open(`shell-v${BUILD_ID}`);
    const url = `${ORIGIN}/assets/index-abc.js`;
    await cache.put(url, new Response("js-bytes"));
    const res = await sw.handleShellAsset(new Request(url));
    expect(await res.text()).toBe("js-bytes");
  });

  it("on a miss, fetches the network AND backfills the shell cache (content-hashed => safe)", async () => {
    (globalThis as any).fetch = vi.fn(async () => new Response("fresh-js", { status: 200 }));
    const url = `${ORIGIN}/assets/index-def.js`;
    const res = await sw.handleShellAsset(new Request(url));
    expect(await res.text()).toBe("fresh-js");
    const cache = await fakeCaches.open(`shell-v${BUILD_ID}`);
    expect(await cache.match(url)).toBeTruthy();
  });
});

describe("handleDoc (network-first with fallback)", () => {
  it("returns the live network response and writes it into the book cache", async () => {
    const doc = { id: "doc-1", position_sentence_id: "s-5" };
    (globalThis as any).fetch = vi.fn(async () => jsonResponse(doc));
    const url = `${ORIGIN}/api/docs/doc-1`;
    const res = await sw.handleDoc(new Request(url), "doc-1");
    expect(await res.json()).toEqual(doc);
    const cache = await fakeCaches.open("book-doc-1");
    expect(await cache.match(url)).toBeTruthy();
  });

  it("returns a reachable server's non-ok response as-is, without falling back to cache", async () => {
    const cache = await fakeCaches.open("book-doc-1");
    await cache.put(`${ORIGIN}/api/docs/doc-1`, jsonResponse({ id: "doc-1", stale: true }));
    (globalThis as any).fetch = vi.fn(async () => jsonResponse({ detail: "not found" }, 404));
    const res = await sw.handleDoc(new Request(`${ORIGIN}/api/docs/doc-1`), "doc-1");
    expect(res.status).toBe(404);
  });

  it("falls back to the cached document when the network times out", async () => {
    vi.useFakeTimers();
    const url = `${ORIGIN}/api/docs/doc-1`;
    const cache = await fakeCaches.open("book-doc-1");
    await cache.put(url, jsonResponse({ id: "doc-1", position_sentence_id: "cached-position" }));
    (globalThis as any).fetch = vi.fn(
      (_input: unknown, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    );

    const pending = sw.handleDoc(new Request(url), "doc-1");
    await vi.advanceTimersByTimeAsync(NETWORK_TIMEOUT_MS);
    const res = await pending;
    const body = await res.json();
    expect(body.position_sentence_id).toBe("cached-position");
  });

  it("synthesizes a 404 when both the network and the cache miss", async () => {
    vi.useFakeTimers();
    (globalThis as any).fetch = vi.fn(
      (_input: unknown, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    );
    const pending = sw.handleDoc(new Request(`${ORIGIN}/api/docs/doc-never-fetched`), "doc-never-fetched");
    await vi.advanceTimersByTimeAsync(NETWORK_TIMEOUT_MS);
    const res = await pending;
    expect(res.status).toBe(404);
  });
});

// ---- Position outbox (M7.3) -------------------------------------------

describe("handleDoc: position-outbox overlay (M7.3, non-negotiable #3)", () => {
  it("overlays a queued outbox row onto the FRESH network response", async () => {
    const url = `${ORIGIN}/api/docs/doc-1`;
    (globalThis as any).fetch = vi.fn(async () =>
      jsonResponse({ id: "doc-1", position_sentence_id: "server-position", position_offset_s: 0, reading_progress: 0.3 }),
    );

    const db = await openDb();
    await putOutboxRow(db, {
      docId: "doc-1",
      position_sentence_id: "local-position",
      position_offset_s: 99,
      queuedAt: Date.now(),
    });

    const res = await sw.handleDoc(new Request(url), "doc-1");
    const body = await res.json();
    expect(body.position_sentence_id).toBe("local-position");
    expect(body.position_offset_s).toBe(99);
    // reading_progress is NOT recomputed -- carried forward from whatever
    // the (fresh, in this case) response said.
    expect(body.reading_progress).toBe(0.3);
  });

  it("overlays a queued outbox row onto the CACHE-FALLBACK response (network unreachable) -- the resync-clobber hazard this whole rule exists for", async () => {
    vi.useFakeTimers();
    const url = `${ORIGIN}/api/docs/doc-1`;
    const cache = await fakeCaches.open("book-doc-1");
    await cache.put(url, jsonResponse({ id: "doc-1", position_sentence_id: "stale-cached-position", position_offset_s: 5 }));
    (globalThis as any).fetch = vi.fn(
      (_input: unknown, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    );

    const db = await openDb();
    await putOutboxRow(db, {
      docId: "doc-1",
      position_sentence_id: "local-position",
      position_offset_s: 77,
      queuedAt: Date.now(),
    });

    const pending = sw.handleDoc(new Request(url), "doc-1");
    await vi.advanceTimersByTimeAsync(NETWORK_TIMEOUT_MS);
    const res = await pending;
    const body = await res.json();
    // NOT "stale-cached-position" -- resyncPositionFromServer would
    // otherwise silently rewind the book to wherever it was when this
    // doc was last successfully fetched, clobbering the queued write.
    expect(body.position_sentence_id).toBe("local-position");
    expect(body.position_offset_s).toBe(77);
  });

  it("does not overlay anything when nothing is queued (both paths behave exactly as M7.2 left them)", async () => {
    const url = `${ORIGIN}/api/docs/doc-1`;
    (globalThis as any).fetch = vi.fn(async () =>
      jsonResponse({ id: "doc-1", position_sentence_id: "server-position", position_offset_s: 0 }),
    );
    const res = await sw.handleDoc(new Request(url), "doc-1");
    const body = await res.json();
    expect(body.position_sentence_id).toBe("server-position");
  });
});

describe("handlePosition (PUT /api/docs/{id}/position, M7.3 non-negotiable #4)", () => {
  const positionUrl = `${ORIGIN}/api/docs/doc-1/position`;
  const docUrl = `${ORIGIN}/api/docs/doc-1`;

  function putRequest(body: { position_sentence_id: string | null; position_offset_s: number }): Request {
    return new Request(positionUrl, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
  }

  it("on a successful network PUT: passes the response through unmodified, mirrors the position into the cached Document, and clears any queued outbox row", async () => {
    const bookCache = await fakeCaches.open("book-doc-1");
    await bookCache.put(docUrl, jsonResponse({ id: "doc-1", position_sentence_id: "old", position_offset_s: 0 }));
    const db = await openDb();
    await putOutboxRow(db, { docId: "doc-1", position_sentence_id: "stale-queued", position_offset_s: 1, queuedAt: 1 });

    const liveDoc = { id: "doc-1", position_sentence_id: "s-9", position_offset_s: 42, reading_progress: 0.5 };
    (globalThis as any).fetch = vi.fn(async () => jsonResponse(liveDoc));

    const res = await sw.handlePosition(putRequest({ position_sentence_id: "s-9", position_offset_s: 42 }), "doc-1");
    expect(await res.json()).toEqual(liveDoc);

    const cachedAfter = await bookCache.match(docUrl);
    expect(await cachedAfter?.json()).toEqual(liveDoc);

    // A fresh server ack supersedes a stale queued write.
    expect(await getOutboxRow(db, "doc-1")).toBeUndefined();
  });

  it("on a network failure: queues the write and synthesizes a 200 carrying the cached Document patched with the new position", async () => {
    const bookCache = await fakeCaches.open("book-doc-1");
    await bookCache.put(
      docUrl,
      jsonResponse({
        id: "doc-1",
        title: "Foo",
        position_sentence_id: "old",
        position_offset_s: 0,
        reading_progress: 0.1,
      }),
    );
    (globalThis as any).fetch = vi.fn(async () => {
      throw new TypeError("network error");
    });

    const res = await sw.handlePosition(
      putRequest({ position_sentence_id: "s-new", position_offset_s: 12.5 }),
      "doc-1",
    );
    expect(res.status).toBe(200);
    const body = await res.json();
    // The store must not be able to tell this apart from a real ack.
    expect(body).toEqual({
      id: "doc-1",
      title: "Foo",
      position_sentence_id: "s-new",
      position_offset_s: 12.5,
      // reading_progress is carried forward unchanged, not recomputed --
      // see queue.ts's overlayPositionOnDocument.
      reading_progress: 0.1,
    });

    const db = await openDb();
    const row = await getOutboxRow(db, "doc-1");
    expect(row?.position_sentence_id).toBe("s-new");
    expect(row?.position_offset_s).toBe(12.5);
  });

  it("coalesces repeated failed PUTs for the same doc into exactly one queued row (never appends)", async () => {
    const bookCache = await fakeCaches.open("book-doc-1");
    await bookCache.put(docUrl, jsonResponse({ id: "doc-1", position_sentence_id: "old", position_offset_s: 0 }));
    (globalThis as any).fetch = vi.fn(async () => {
      throw new TypeError("network error");
    });

    await sw.handlePosition(putRequest({ position_sentence_id: "s-1", position_offset_s: 1 }), "doc-1");
    await sw.handlePosition(putRequest({ position_sentence_id: "s-2", position_offset_s: 2 }), "doc-1");
    await sw.handlePosition(putRequest({ position_sentence_id: "s-3", position_offset_s: 3 }), "doc-1");

    const db = await openDb();
    const rows = await listOutboxRows(db);
    expect(rows).toHaveLength(1);
    expect(rows[0].position_sentence_id).toBe("s-3");
  });

  it("a reachable server's own non-ok response passes through as-is, without queuing (same rule handleDoc follows)", async () => {
    (globalThis as any).fetch = vi.fn(async () => jsonResponse({ detail: "validation error" }, 422));
    const res = await sw.handlePosition(putRequest({ position_sentence_id: "s-1", position_offset_s: 1 }), "doc-1");
    expect(res.status).toBe(422);
    const db = await openDb();
    expect(await getOutboxRow(db, "doc-1")).toBeUndefined();
  });

  it("still queues the write (for later replay) even when there's no cached Document to patch, failing safe with a 503 instead of fabricating one", async () => {
    (globalThis as any).fetch = vi.fn(async () => {
      throw new TypeError("network error");
    });
    const res = await sw.handlePosition(
      putRequest({ position_sentence_id: "s-1", position_offset_s: 1 }),
      "doc-never-fetched",
    );
    expect(res.status).toBe(503);
    const db = await openDb();
    expect(await getOutboxRow(db, "doc-never-fetched")).toBeTruthy();
  });
});

describe("outbox replay: sync + message triggers", () => {
  it("the 'sync' listener replays the outbox when its tag matches, PUTting and deleting the row on success", async () => {
    const db = await openDb();
    await putOutboxRow(db, { docId: "doc-1", position_sentence_id: "s-1", position_offset_s: 1, queuedAt: 1 });
    (globalThis as any).fetch = vi.fn(async () => jsonResponse({ id: "doc-1" }));

    const event = fakeSyncEvent(sw.POSITION_SYNC_TAG);
    listeners.sync(event);
    expect(event.waitUntil).toHaveBeenCalledTimes(1);
    await event.waitUntil.mock.calls[0][0];

    expect(await getOutboxRow(db, "doc-1")).toBeUndefined();
    const [calledUrl, calledInit] = (globalThis as any).fetch.mock.calls[0];
    expect(calledUrl).toBe("/api/docs/doc-1/position");
    expect(calledInit.method).toBe("PUT");
  });

  it("the 'sync' listener does nothing for a non-matching tag", async () => {
    const db = await openDb();
    await putOutboxRow(db, { docId: "doc-1", position_sentence_id: "s-1", position_offset_s: 1, queuedAt: 1 });
    const event = fakeSyncEvent("some-other-registrations-tag");
    listeners.sync(event);
    expect(event.waitUntil).not.toHaveBeenCalled();
    expect(await getOutboxRow(db, "doc-1")).toBeTruthy();
  });

  it("the 'message' listener replays the outbox on a {type: 'replayOutbox'} message -- the fallback trigger where Background Sync isn't available", async () => {
    const db = await openDb();
    await putOutboxRow(db, { docId: "doc-1", position_sentence_id: "s-1", position_offset_s: 1, queuedAt: 1 });
    (globalThis as any).fetch = vi.fn(async () => jsonResponse({ id: "doc-1" }));

    const event = fakeMessageEvent({ type: "replayOutbox" });
    listeners.message(event);
    expect(event.waitUntil).toHaveBeenCalledTimes(1);
    await event.waitUntil.mock.calls[0][0];

    expect(await getOutboxRow(db, "doc-1")).toBeUndefined();
  });

  it("a failed replay PUT leaves the row queued -- a transient failure must not lose the write", async () => {
    const db = await openDb();
    await putOutboxRow(db, { docId: "doc-1", position_sentence_id: "s-1", position_offset_s: 1, queuedAt: 1 });
    (globalThis as any).fetch = vi.fn(async () => new Response("", { status: 500 }));

    const event = fakeMessageEvent({ type: "replayOutbox" });
    listeners.message(event);
    await event.waitUntil.mock.calls[0][0];

    expect(await getOutboxRow(db, "doc-1")).toBeTruthy();
  });

  it("the pre-existing 'skipWaiting' message type still works unchanged", async () => {
    const event = fakeMessageEvent({ type: "skipWaiting" });
    listeners.message(event);
    expect((globalThis as any).self.skipWaiting).toHaveBeenCalled();
  });
});

describe("handleFailFast", () => {
  it("returns the live response when the network answers in time", async () => {
    (globalThis as any).fetch = vi.fn(async () => jsonResponse({ pressure: false }));
    const res = await sw.handleFailFast(new Request(`${ORIGIN}/api/gpu`));
    expect(res.status).toBe(200);
  });

  it("synthesizes an immediate error instead of hanging when the network never answers", async () => {
    vi.useFakeTimers();
    (globalThis as any).fetch = vi.fn(
      (_input: unknown, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
        }),
    );
    const pending = sw.handleFailFast(new Request(`${ORIGIN}/api/gpu`));
    await vi.advanceTimersByTimeAsync(NETWORK_TIMEOUT_MS);
    const res = await pending;
    expect(res.status).toBe(503);
  });
});

describe("fetchWithTimeout", () => {
  it("resolves with whatever the underlying fetch resolves, well within the timeout", async () => {
    (globalThis as any).fetch = vi.fn(async () => new Response("ok"));
    const res = await sw.fetchWithTimeout(new Request(`${ORIGIN}/api/gpu`), 4000);
    expect(await res.text()).toBe("ok");
  });

  it("aborts the underlying fetch and rejects once the timeout elapses", async () => {
    vi.useFakeTimers();
    let sawAbort = false;
    (globalThis as any).fetch = vi.fn(
      (_input: unknown, init: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal?.addEventListener("abort", () => {
            sawAbort = true;
            reject(new DOMException("aborted", "AbortError"));
          });
        }),
    );
    const pending = sw.fetchWithTimeout(new Request(`${ORIGIN}/api/gpu`), 1000);
    const assertion = expect(pending).rejects.toThrow();
    await vi.advanceTimersByTimeAsync(1000);
    await assertion;
    expect(sawAbort).toBe(true);
  });
});
