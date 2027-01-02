import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  chapterIdForSentence,
  eventsBack,
  resetOwnPositionWrite,
  useReaderStore,
} from "./reader";
import type { Document, DocumentText, GenerationState, Settings } from "../api/types";

const baseDoc: Document = {
  id: "doc-a",
  title: "A",
  filename: "a.pdf",
  format: "pdf",
  page_count: null,
  status: "extracting",
  error: null,
  created_at: "2026-01-01T00:00:00Z",
  engine_id: null,
  voice_id: null,
  speed: 1,
  learning: false,
  text_damaged: false, text_growing: false,
  skip_captions: false,
  skip_footnotes: false,
  skip_tables: false,
  skip_front_matter: true,
  skip_references: true,
  position_sentence_id: null,
  position_offset_s: 0,
  total_words: null,
  library_book_id: null,
  has_cover: false,
  cover_version: null,
  reading_progress: null,
  last_active_at: null,
  background_synthesis: false,
  audio_mode: "save",
  finished: false,
  deleted_at: null,
  ephemeral: false,
  bookmark_count: 0,
  readable: false,
  collection_ids: [],
};

function resetStore() {
  useReaderStore.setState({
    documents: [],
    currentDocId: null,
    currentDoc: null,
    text: null,
    chunks: [],
    readiness: {},
    currentChapterId: null,
    extraction: null,
    engines: [],
    libraryLoading: false,
    docLoading: false,
    openError: null,
    error: null,
    settings: null,
    synthesisProgress: {},
  });
}

const baseSettings: Settings = {
  default_engine_id: "kokoro",
  default_voice_id: "af_heart",
  default_speed: 1.0,
  default_skip_captions: false,
  default_skip_footnotes: false,
  default_skip_tables: false,
  default_skip_front_matter: true,
  default_skip_references: true,
  vram_reserve_mb: 4096,
  // The generated Settings type requires the fields the api always
  // returns (see the defaults in apps/api/app/models.py).
  add_opened_files: false,
  skip_credits: true,
  start_at_body: true,
  auto_rewind: true,
  skip_back_s: 15,
  skip_forward_s: 30,
  opus_bitrate_kbps: 24,
  downloads_paused: false,
  keep_earlier_voices: true,
  organize_library: false,
  collection_folders: false,
  library_files: false,
};

describe("useReaderStore", () => {
  beforeEach(resetStore);

  it("setCurrentChapter updates currentChapterId", () => {
    useReaderStore.getState().setCurrentChapter("ch-1");
    expect(useReaderStore.getState().currentChapterId).toBe("ch-1");
  });

  it("onExtractProgress only tracks progress for the open document", () => {
    useReaderStore.setState({ currentDocId: "doc-a" });

    useReaderStore.getState().onExtractProgress("doc-b", "blocks", 50);
    expect(useReaderStore.getState().extraction).toBeNull();

    useReaderStore.getState().onExtractProgress("doc-a", "blocks", 50);
    expect(useReaderStore.getState().extraction).toEqual({ stage: "blocks", pct: 50 });
  });

  it("onExtractFailed marks the matching document failed with its error", () => {
    useReaderStore.setState({ documents: [baseDoc] });

    useReaderStore.getState().onExtractFailed("doc-a", "boom");

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-a");
    expect(doc?.status).toBe("failed");
    expect(doc?.error).toBe("boom");
  });

  it("removeDocument-style state reset clears the open document when it matches", () => {
    useReaderStore.setState({
      documents: [baseDoc],
      currentDocId: "doc-a",
      currentDoc: baseDoc,
    });

    useReaderStore.getState().closeDocument();

    expect(useReaderStore.getState().currentDocId).toBeNull();
    expect(useReaderStore.getState().currentDoc).toBeNull();
    expect(useReaderStore.getState().text).toBeNull();
  });

});

describe("updateSettings (skip toggles)", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    resetStore();
    useReaderStore.setState({
      documents: [baseDoc],
      currentDocId: baseDoc.id,
      currentDoc: baseDoc,
    });
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("PATCHes skip_footnotes and updates currentDoc + the matching library entry in place", async () => {
    const patched = { ...baseDoc, skip_footnotes: true };
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(url).toBe(`/api/docs/${baseDoc.id}/settings`);
      expect(init?.method).toBe("PATCH");
      expect(JSON.parse(String(init?.body))).toEqual({ skip_footnotes: true });
      return new Response(JSON.stringify(patched), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().updateSettings({ skip_footnotes: true });

    expect(useReaderStore.getState().currentDoc?.skip_footnotes).toBe(true);
    expect(useReaderStore.getState().documents.find((d) => d.id === baseDoc.id)?.skip_footnotes).toBe(true);
  });

  it("propagates a PATCH failure without touching currentDoc (caller reverts optimistic UI)", async () => {
    globalThis.fetch = vi.fn(async () => new Response("boom", { status: 500 })) as unknown as typeof fetch;

    await expect(useReaderStore.getState().updateSettings({ skip_footnotes: true })).rejects.toThrow();
    expect(useReaderStore.getState().currentDoc?.skip_footnotes).toBe(false);
  });

  it("a reply that lands after switching books updates its library entry, not the open book", async () => {
    const other = { ...baseDoc, id: "doc-b", title: "Other book" };
    let reply!: (r: Response) => void;
    globalThis.fetch = vi.fn(
      () => new Promise<Response>((resolve) => (reply = resolve)),
    ) as unknown as typeof fetch;
    useReaderStore.setState({ documents: [baseDoc, other] });

    const pending = useReaderStore.getState().updateSettings({ speed: 1.5 });
    useReaderStore.setState({ currentDocId: other.id, currentDoc: other });
    reply(new Response(JSON.stringify({ ...baseDoc, speed: 1.5 }), { status: 200 }));
    await pending;

    const s = useReaderStore.getState();
    expect(s.currentDoc).toEqual(other);
    expect(s.documents.find((d) => d.id === baseDoc.id)?.speed).toBe(1.5);
  });

  it("does nothing when there's no open document", async () => {
    resetStore();
    const fetchMock = vi.fn();
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().updateSettings({ skip_captions: true });

    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("onExtractDone", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("refetches the document and merges title/page_count/total_words into the matching library entry", async () => {
    const stem = { ...baseDoc, id: "doc-x", title: "outline", status: "extracting" as const };
    useReaderStore.setState({ documents: [stem] });
    const refreshed = {
      ...stem,
      title: "The Annex Diaries (sample outline EPUB)",
      page_count: 42,
      total_words: 5000,
      status: "ready" as const,
    };
    const fetchMock = vi.fn(async (url: string) => {
      expect(url).toBe("/api/docs/doc-x");
      return new Response(JSON.stringify(refreshed), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().onExtractDone("doc-x");

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-x");
    expect(doc?.title).toBe("The Annex Diaries (sample outline EPUB)");
    expect(doc?.page_count).toBe(42);
    expect(doc?.total_words).toBe(5000);
    expect(doc?.status).toBe("ready");
  });

  it("also updates currentDoc (via openDocument) when the extracted doc is the one open", async () => {
    const stem = { ...baseDoc, id: "doc-y", title: "outline", status: "extracting" as const };
    useReaderStore.setState({ documents: [stem], currentDocId: "doc-y", currentDoc: stem });
    const refreshed = { ...stem, title: "Real Title", status: "ready" as const };
    globalThis.fetch = vi.fn(async (url: string) => {
      if (url === "/api/docs/doc-y") return new Response(JSON.stringify(refreshed), { status: 200 });
      if (url === "/api/docs/doc-y/text") {
        return new Response(
          JSON.stringify({ title: "Real Title", page_count: 1, chapters: [], blocks: [] }),
          { status: 200 },
        );
      }
      if (url === "/api/docs/doc-y/chunks") {
        return new Response(JSON.stringify({ chunks: [], readiness: {} }), { status: 200 });
      }
      return new Response("not found", { status: 404 });
    }) as unknown as typeof fetch;

    await useReaderStore.getState().onExtractDone("doc-y");

    expect(useReaderStore.getState().currentDoc?.title).toBe("Real Title");
    expect(useReaderStore.getState().extraction).toBeNull();
  });

  it("falls back to a local status flip when the refetch itself fails", async () => {
    const stem = { ...baseDoc, id: "doc-z", title: "outline", status: "extracting" as const };
    useReaderStore.setState({ documents: [stem] });
    globalThis.fetch = vi.fn(async () => new Response("boom", { status: 500 })) as unknown as typeof fetch;

    await useReaderStore.getState().onExtractDone("doc-z");

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-z");
    expect(doc?.status).toBe("ready");
    expect(doc?.title).toBe("outline");
  });
});

// The GLOBAL-topic counterparts of onExtractProgress/onExtractDone/
// onExtractFailed above -- subscribed in App.tsx for EVERY document (not
// just currentDocId), so the library grid gets live stage/pct and
// ready/failed transitions for documents nobody has opened. See
// `Library.tsx`'s `ExtractionStatus`/grid-ordering tests for how the
// patched-in fields are actually rendered.
describe("onLibraryExtractProgress / onLibraryExtractDone / onLibraryExtractFailed", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("onLibraryExtractProgress patches extract_stage/extract_pct onto the matching document, for ANY document (not just the open one)", () => {
    const other = { ...baseDoc, id: "doc-other" };
    useReaderStore.setState({ documents: [baseDoc, other], currentDocId: "doc-a" });

    useReaderStore.getState().onLibraryExtractProgress("doc-other", "blocks", 63);

    const docs = useReaderStore.getState().documents;
    const patched = docs.find((d) => d.id === "doc-other");
    expect(patched?.extract_stage).toBe("blocks");
    expect(patched?.extract_pct).toBe(63);
    // The open document (doc-a) is untouched by this call -- only
    // onExtractProgress (the per-doc-topic handler) updates `extraction`.
    const untouched = docs.find((d) => d.id === "doc-a");
    expect(untouched?.extract_stage).toBeUndefined();
    expect(untouched?.extract_pct).toBeUndefined();
    expect(useReaderStore.getState().extraction).toBeNull();
  });

  it("a folder being read in changes the store a few times, not at every event", async () => {
    const ids = Array.from({ length: 50 }, (_, i) => `doc-${i}`);
    useReaderStore.setState({ documents: ids.map((id) => ({ ...baseDoc, id })) });
    let changes = 0;
    const stop = useReaderStore.subscribe(() => changes++);
    for (const pct of [0, 50, 100]) for (const id of ids) useReaderStore.getState().onLibraryExtractProgress(id, "blocks", pct);
    // This one is done before its last stage was shown: that one is old now.
    useReaderStore.getState().onLibraryExtractFailed("doc-7", "boom");
    await vi.waitFor(() => expect(useReaderStore.getState().documents[49].extract_pct).toBe(100));
    stop();
    expect(changes).toBeLessThan(6);
    expect(useReaderStore.getState().documents.filter((d) => d.extract_pct === 100)).toHaveLength(49);
    expect(useReaderStore.getState().documents[7].extract_stage).toBeNull();
  });

  it("onLibraryExtractDone refetches the document and clears extraction fields via the refetched row", async () => {
    const stem = {
      ...baseDoc,
      id: "doc-x",
      status: "extracting" as const,
      extract_stage: "chunk",
      extract_pct: 90,
    };
    useReaderStore.setState({ documents: [stem] });
    const refreshed = { ...baseDoc, id: "doc-x", status: "ready" as const, extract_stage: null, extract_pct: null };
    globalThis.fetch = vi.fn(async (url: string) => {
      expect(url).toBe("/api/docs/doc-x");
      return new Response(JSON.stringify(refreshed), { status: 200 });
    }) as unknown as typeof fetch;

    await useReaderStore.getState().onLibraryExtractDone("doc-x");

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-x");
    expect(doc?.status).toBe("ready");
    expect(doc?.extract_stage).toBeNull();
    expect(doc?.extract_pct).toBeNull();
  });

  it.each([
    ["doc-other", "looks like a bad scan"],
    ["doc-x", null], // open: the reader itself says it
  ])("onLibraryExtractDone says that a new book is a bad scan (open: %s)", async (open, said) => {
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-x" }], currentDocId: open, notice: null });
    const read = { ...baseDoc, id: "doc-x", title: "Margin", text_damaged: true };
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify(read), { status: 200 })) as unknown as typeof fetch;

    await useReaderStore.getState().onLibraryExtractDone("doc-x");

    const { notice } = useReaderStore.getState();
    if (said) expect(notice).toContain(said);
    else expect(notice).toBeNull();
    useReaderStore.setState({ notice: null });
  });

  it("onLibraryExtractDone falls back to a local status flip (and clears progress fields) when the refetch fails", async () => {
    const stem = {
      ...baseDoc,
      id: "doc-z",
      status: "extracting" as const,
      extract_stage: "blocks",
      extract_pct: 50,
    };
    useReaderStore.setState({ documents: [stem] });
    globalThis.fetch = vi.fn(async () => new Response("boom", { status: 500 })) as unknown as typeof fetch;

    await useReaderStore.getState().onLibraryExtractDone("doc-z");

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-z");
    expect(doc?.status).toBe("ready");
    expect(doc?.extract_stage).toBeNull();
    expect(doc?.extract_pct).toBeNull();
  });

  it("onLibraryExtractFailed marks the matching document failed and clears progress fields", () => {
    const stem = {
      ...baseDoc,
      id: "doc-a",
      status: "extracting" as const,
      extract_stage: "blocks",
      extract_pct: 20,
    };
    useReaderStore.setState({ documents: [stem] });

    useReaderStore.getState().onLibraryExtractFailed("doc-a", "boom");

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-a");
    expect(doc?.status).toBe("failed");
    expect(doc?.error).toBe("boom");
    expect(doc?.extract_stage).toBeNull();
    expect(doc?.extract_pct).toBeNull();
  });
});

// `cover.ready` -- fires after `extract.done`, once the cover thumbnail
// file actually exists, so the grid can flip off the placeholder without
// the stale `has_cover: false` a same-moment `extract.done` refetch would
// have seen.
describe("onCoverReady", () => {
  beforeEach(resetStore);

  it("patches has_cover to true on the matching document only, without touching anything else", () => {
    const a = { ...baseDoc, id: "doc-a", status: "ready" as const, has_cover: false };
    const b = { ...baseDoc, id: "doc-b", status: "ready" as const, has_cover: false };
    useReaderStore.setState({ documents: [a, b] });

    useReaderStore.getState().onCoverReady("doc-a");

    const docs = useReaderStore.getState().documents;
    expect(docs.find((d) => d.id === "doc-a")?.has_cover).toBe(true);
    // Every other field on doc-a is untouched -- this is a one-field patch,
    // not a refetch.
    expect(docs.find((d) => d.id === "doc-a")).toEqual({ ...a, has_cover: true });
    // doc-b is left alone entirely.
    expect(docs.find((d) => d.id === "doc-b")).toEqual(b);
  });

  it("is a no-op when no document matches the id", () => {
    const a = { ...baseDoc, id: "doc-a", has_cover: false };
    useReaderStore.setState({ documents: [a] });

    useReaderStore.getState().onCoverReady("doc-does-not-exist");

    expect(useReaderStore.getState().documents).toEqual([a]);
  });
});

describe("reextractDocument", () => {
  const originalFetch = globalThis.fetch;

  // Mirrors `api/sse.test.ts`'s FakeEventSource: `sse.ts` reads
  // `globalThis.EventSource` at call time, so a lazily-installed fake
  // works even though jsdom itself doesn't implement EventSource.
  class FakeEventSource {
    static instances: FakeEventSource[] = [];
    url: string;
    listeners = new Map<string, Set<(ev: MessageEvent<string>) => void>>();

    constructor(url: string) {
      this.url = url;
      FakeEventSource.instances.push(this);
    }

    addEventListener(name: string, cb: (ev: MessageEvent<string>) => void) {
      if (!this.listeners.has(name)) this.listeners.set(name, new Set());
      this.listeners.get(name)!.add(cb);
    }

    removeEventListener(name: string, cb: (ev: MessageEvent<string>) => void) {
      this.listeners.get(name)?.delete(cb);
    }

    close() {}

    emit(name: string, data: unknown) {
      const raw = JSON.stringify(data);
      for (const cb of this.listeners.get(name) ?? []) {
        cb({ data: raw } as MessageEvent<string>);
      }
    }
  }

  beforeEach(() => {
    resetStore();
    FakeEventSource.instances = [];
    (globalThis as unknown as { EventSource: unknown }).EventSource = FakeEventSource;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    delete (globalThis as { EventSource?: unknown }).EventSource;
  });

  // Each test below uses its own doc id: `api/sse.ts` keeps a module-level
  // `connections` map keyed by URL that outlives any single test (it's a
  // real singleton, unlike the store), so re-using one id across tests
  // would make a later `subscribeToEvents` call silently reuse an earlier
  // test's now-orphaned `FakeEventSource` instead of creating a fresh one.

  it("POSTs /reextract and applies the returned (already-extracting) document", async () => {
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-post", status: "ready" }] });
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(url).toBe("/api/docs/doc-post/reextract");
      expect(init?.method).toBe("POST");
      return new Response(JSON.stringify({ ...baseDoc, id: "doc-post", status: "extracting" }), {
        status: 202,
      });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().reextractDocument("doc-post");

    expect(fetchMock).toHaveBeenCalledOnce();
    expect(useReaderStore.getState().documents[0].status).toBe("extracting");
  });

  it("also updates currentDoc when the re-extracted document is the one open", async () => {
    useReaderStore.setState({
      documents: [{ ...baseDoc, id: "doc-current", status: "ready" }],
      currentDocId: "doc-current",
      currentDoc: { ...baseDoc, id: "doc-current", status: "ready" },
    });
    globalThis.fetch = vi.fn(
      async () =>
        new Response(JSON.stringify({ ...baseDoc, id: "doc-current", status: "extracting" }), { status: 202 }),
    ) as unknown as typeof fetch;

    await useReaderStore.getState().reextractDocument("doc-current");

    expect(useReaderStore.getState().currentDoc?.status).toBe("extracting");
  });

  it("subscribes to the doc's own SSE stream and applies extract.done even when it isn't the open document", async () => {
    useReaderStore.setState({
      documents: [{ ...baseDoc, id: "doc-done", status: "ready" }],
      currentDocId: null,
    });
    // POST /reextract flips to "extracting"; `onExtractDone`'s own GET
    // refetch (triggered by the `extract.done` emit below) then returns the
    // final "ready" document with its real extracted title.
    globalThis.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return new Response(JSON.stringify({ ...baseDoc, id: "doc-done", status: "extracting" }), {
          status: 202,
        });
      }
      expect(url).toBe("/api/docs/doc-done");
      return new Response(
        JSON.stringify({ ...baseDoc, id: "doc-done", status: "ready", title: "Real Title" }),
        { status: 200 },
      );
    }) as unknown as typeof fetch;

    await useReaderStore.getState().reextractDocument("doc-done");

    const source = FakeEventSource.instances.find((s) => s.url === "/api/docs/doc-done/events");
    expect(source).toBeTruthy();

    source!.emit("extract.done", {
      doc_id: "doc-done",
      page_count: 3,
      chapter_count: 2,
      chunk_count: 10,
      elapsed_s: 0.4,
    });
    // onExtractDone's refetch is awaited internally but the SSE handler in
    // `reextractDocument` fires it without awaiting -- a macrotask flush
    // (rather than a fixed number of `Promise.resolve()` ticks) reliably
    // drains however many microtasks the fetch mock's own Response body
    // read takes.
    await new Promise((resolve) => setTimeout(resolve, 0));

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-done");
    expect(doc?.status).toBe("ready");
    expect(doc?.title).toBe("Real Title");
  });

  it("applies extract.failed from its own subscription, with the error", async () => {
    useReaderStore.setState({
      documents: [{ ...baseDoc, id: "doc-failed", status: "ready" }],
      currentDocId: null,
    });
    globalThis.fetch = vi.fn(
      async () =>
        new Response(JSON.stringify({ ...baseDoc, id: "doc-failed", status: "extracting" }), { status: 202 }),
    ) as unknown as typeof fetch;

    await useReaderStore.getState().reextractDocument("doc-failed");

    const source = FakeEventSource.instances.find((s) => s.url === "/api/docs/doc-failed/events");
    source!.emit("extract.failed", { doc_id: "doc-failed", error: "boom" });

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-failed");
    expect(doc?.status).toBe("failed");
    expect(doc?.error).toBe("boom");
  });

  it("propagates a 409 (already extracting) without touching the document", async () => {
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-409", status: "extracting" }] });
    globalThis.fetch = vi.fn(
      async () => new Response(JSON.stringify({ detail: "already extracting" }), { status: 409 }),
    ) as unknown as typeof fetch;

    await expect(useReaderStore.getState().reextractDocument("doc-409")).rejects.toThrow();
  });
});

describe("chapterIdForSentence", () => {
  const text: DocumentText = {
    title: "T",
    page_count: 3,
    chapters: [
      { id: "ch-0", index: 0, title: "One", level: 1, start_page: 1, block_ids: ["b0"] },
      { id: "ch-1", index: 1, title: "Two", level: 1, start_page: 2, block_ids: ["b1"] },
    ],
    blocks: [
      {
        id: "b0",
        chapter_id: "ch-0",
        kind: "text",
        page: 1,
        skippable: false,
        text: "Hello.",
        char_start: 0,
        char_end: 6,
        sentences: [{ id: "b0:s0", block_id: "b0", char_start: 0, char_end: 6 }],
      },
      {
        id: "b1",
        chapter_id: "ch-1",
        kind: "text",
        page: 2,
        skippable: false,
        text: "World.",
        char_start: 6,
        char_end: 12,
        sentences: [{ id: "b1:s0", block_id: "b1", char_start: 6, char_end: 12 }],
      },
    ],
  };

  it("resolves a sentence id to its block's chapter, even in a later chapter", () => {
    expect(chapterIdForSentence(text, "b1:s0")).toBe("ch-1");
  });

  it("returns null for a null sentence id (no saved position)", () => {
    expect(chapterIdForSentence(text, null)).toBeNull();
  });

  it("returns null for an unknown/stale sentence id instead of throwing", () => {
    expect(chapterIdForSentence(text, "b99:s0")).toBeNull();
  });
});

describe("settings (app-level defaults)", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("loadSettings GETs /api/settings and stores the result", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      expect(url).toBe("/api/settings");
      return new Response(JSON.stringify(baseSettings), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().loadSettings();

    expect(useReaderStore.getState().settings).toEqual(baseSettings);
  });

  it("loadSettings records the error instead of throwing on failure", async () => {
    globalThis.fetch = vi.fn(async () => new Response("boom", { status: 500 })) as unknown as typeof fetch;

    await useReaderStore.getState().loadSettings();

    expect(useReaderStore.getState().settings).toBeNull();
    expect(useReaderStore.getState().error).toBeTruthy();
  });

  it("saveSettings PUTs the partial update and replaces settings with the response", async () => {
    useReaderStore.setState({ settings: baseSettings });
    const updated = { ...baseSettings, default_voice_id: "af_bella", default_speed: 1.5 };
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(url).toBe("/api/settings");
      expect(init?.method).toBe("PUT");
      expect(JSON.parse(String(init?.body))).toEqual({
        default_voice_id: "af_bella",
        default_speed: 1.5,
      });
      return new Response(JSON.stringify(updated), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore
      .getState()
      .saveSettings({ default_voice_id: "af_bella", default_speed: 1.5 });

    expect(useReaderStore.getState().settings).toEqual(updated);
  });

  it("saveSettings propagates a failed PUT without touching settings", async () => {
    useReaderStore.setState({ settings: baseSettings });
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify({ detail: "bad" }), { status: 400 })) as unknown as typeof fetch;

    await expect(useReaderStore.getState().saveSettings({ default_engine_id: "nope" })).rejects.toThrow();
    expect(useReaderStore.getState().settings).toEqual(baseSettings);
  });
});

describe("refreshSynthesisProgress", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  const progress = {
    engine_id: "kokoro",
    voice_id: "af_heart",
    total: 10,
    ready: 3,
    degraded: 0,
    failed: 0,
    pending: 7,
    synthesizing: 0,
    fraction: 0.3,
    per_chapter: [{ chapter_id: "ch1", total: 10, ready: 3 }],
  };

  it("fetches coverage for the doc's own engine/voice and stores it keyed by doc id", async () => {
    const fetchMock = vi.fn(async (url: string) => {
      expect(url).toBe("/api/docs/doc-a/synthesis");
      return new Response(JSON.stringify(progress), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().refreshSynthesisProgress("doc-a");

    expect(useReaderStore.getState().synthesisProgress["doc-a"]).toEqual(progress);
  });

  it("a whole library's answers change the store a few times, not once each", async () => {
    globalThis.fetch = vi.fn(async () => new Response(JSON.stringify(progress), { status: 200 })) as unknown as typeof fetch;
    let changes = 0;
    const stop = useReaderStore.subscribe(() => changes++);
    await Promise.all(Array.from({ length: 100 }, (_, i) => useReaderStore.getState().refreshSynthesisProgress(`doc-${i}`)));
    await vi.waitFor(() => expect(Object.keys(useReaderStore.getState().synthesisProgress)).toHaveLength(100));
    stop();
    expect(changes).toBeLessThan(5);
  });

  it("keeps the answers that come after the store was updated", async () => {
    const answer: Record<string, () => void> = {};
    globalThis.fetch = vi.fn(
      (url: string) =>
        new Promise<Response>((resolve) => {
          answer[url.split("/")[3]] = () => resolve(new Response(JSON.stringify(progress), { status: 200 }));
        }),
    ) as unknown as typeof fetch;
    const ids = ["doc-1", "doc-2", "doc-3"];
    const asked = ids.map((id) => useReaderStore.getState().refreshSynthesisProgress(id));
    for (const [i, id] of ids.entries()) {
      answer[id]();
      await asked[i];
    }
    await vi.waitFor(() => expect(Object.keys(useReaderStore.getState().synthesisProgress).sort()).toEqual(ids));
  });

  it("merges into synthesisProgress without clobbering other documents' entries", async () => {
    useReaderStore.setState({ synthesisProgress: { "doc-other": { ...progress, total: 5 } } });
    globalThis.fetch = vi.fn(
      async () => new Response(JSON.stringify(progress), { status: 200 }),
    ) as unknown as typeof fetch;

    await useReaderStore.getState().refreshSynthesisProgress("doc-a");
    await vi.waitFor(() => expect(useReaderStore.getState().synthesisProgress["doc-a"]).toBeDefined());

    const state = useReaderStore.getState().synthesisProgress;
    expect(state["doc-a"]).toEqual(progress);
    expect(state["doc-other"].total).toBe(5);
  });

  it("swallows a failed fetch instead of throwing, leaving prior data in place", async () => {
    useReaderStore.setState({ synthesisProgress: { "doc-a": progress } });
    globalThis.fetch = vi.fn(async () => new Response("boom", { status: 500 })) as unknown as typeof fetch;

    await expect(useReaderStore.getState().refreshSynthesisProgress("doc-a")).resolves.toBeUndefined();
    expect(useReaderStore.getState().synthesisProgress["doc-a"]).toEqual(progress);
  });
});

describe("removeDocument clears synthesisProgress for the deleted doc", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("drops the entry keyed by the deleted doc id", async () => {
    useReaderStore.setState({
      documents: [{ ...baseDoc, id: "doc-a" }, { ...baseDoc, id: "doc-b" }],
      synthesisProgress: {
        "doc-a": {
          engine_id: "kokoro", voice_id: "af_heart", total: 1, ready: 1, degraded: 0,
          failed: 0, pending: 0, synthesizing: 0, fraction: 1, per_chapter: [],
        },
        "doc-b": {
          engine_id: "kokoro", voice_id: "af_heart", total: 2, ready: 0, degraded: 0,
          failed: 0, pending: 2, synthesizing: 0, fraction: 0, per_chapter: [],
        },
      },
    });
    globalThis.fetch = vi.fn(async () => new Response(null, { status: 204 })) as unknown as typeof fetch;

    await useReaderStore.getState().removeDocument("doc-a");

    const progress = useReaderStore.getState().synthesisProgress;
    expect(progress["doc-a"]).toBeUndefined();
    expect(progress["doc-b"]).toBeDefined();
  });

  it("the player's late position save for the deleted book is skipped until it is restored (#352)", async () => {
    const calls: string[] = [];
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-a" }] });
    globalThis.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      if (init?.method === "DELETE") return new Response(null, { status: 204 });
      return new Response(JSON.stringify(url.endsWith("/api/docs") || url.includes("trash") ? [] : baseDoc), { status: 200 });
    }) as unknown as typeof fetch;
    const save = () =>
      useReaderStore
        .getState()
        .updateDocumentPositionById("doc-a", { position_sentence_id: "b1:s0", position_offset_s: 0 });
    const puts = () => calls.filter((c) => c.startsWith("PUT"));

    const removed = useReaderStore.getState().removeDocument("doc-a");
    await save();
    await removed;
    await save();
    expect(puts()).toEqual([]);

    await useReaderStore.getState().restoreDocument("doc-a");
    await save();
    expect(puts()).toEqual(["PUT /api/docs/doc-a/position"]);
  });

  it("saves positions again when the delete failed", async () => {
    globalThis.fetch = vi.fn(async (_url: string, init?: RequestInit) =>
      init?.method === "DELETE"
        ? new Response(JSON.stringify({ detail: "busy" }), { status: 500 })
        : new Response(JSON.stringify(baseDoc), { status: 200 }),
    ) as unknown as typeof fetch;
    await expect(useReaderStore.getState().removeDocument("doc-c")).rejects.toThrow();
    await useReaderStore.getState().updateDocumentPositionById("doc-c", { position_sentence_id: null, position_offset_s: 0 });
    expect(vi.mocked(globalThis.fetch).mock.calls.at(-1)?.[1]?.method).toBe("PUT");
  });
});

describe("position saves are addressed by document id", () => {
  const originalFetch = globalThis.fetch;
  const docA: Document = { ...baseDoc, id: "doc-a", title: "A", status: "ready" };
  const docB: Document = { ...baseDoc, id: "doc-b", title: "B", status: "ready" };

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("PUTs to the named document even while a different one is open", async () => {
    // The regression: the player's position save runs from an effect
    // cleanup/unmount, which fires AFTER `openDocument` has already pointed
    // `currentDocId` at the next document. A save routed through
    // `currentDocId` therefore wrote the sentence id the player measured in
    // doc-a onto doc-b -- and since sentence ids are per-document, `b814:s0`
    // is a perfectly valid (but unrelated) sentence over there, so nothing
    // rejected it and doc-b's real reading position was gone.
    useReaderStore.setState({
      documents: [docA, docB],
      currentDocId: docB.id,
      currentDoc: docB,
    });
    const savedA = { ...docA, position_sentence_id: "b814:s0", position_offset_s: 12.5 };
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(url).toBe("/api/docs/doc-a/position");
      expect(init?.method).toBe("PUT");
      return new Response(JSON.stringify(savedA), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().updateDocumentPositionById(docA.id, {
      position_sentence_id: "b814:s0",
      position_offset_s: 12.5,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const state = useReaderStore.getState();
    expect(state.documents.find((d) => d.id === "doc-a")?.position_sentence_id).toBe("b814:s0");
    // doc-b is untouched -- neither its stored position nor its "I am the
    // open document" status.
    expect(state.documents.find((d) => d.id === "doc-b")?.position_sentence_id).toBeNull();
    expect(state.currentDoc?.id).toBe("doc-b");
  });

  it("keeps currentDoc in step when the save IS for the open document", async () => {
    useReaderStore.setState({ documents: [docA], currentDocId: docA.id, currentDoc: docA });
    const saved = { ...docA, position_sentence_id: "b7:s1", position_offset_s: 3 };
    globalThis.fetch = vi.fn(
      async () => new Response(JSON.stringify(saved), { status: 200 }),
    ) as unknown as typeof fetch;

    await useReaderStore.getState().updateDocumentPositionById(docA.id, {
      position_sentence_id: "b7:s1",
      position_offset_s: 3,
    });

    expect(useReaderStore.getState().currentDoc?.position_sentence_id).toBe("b7:s1");
  });

  it("updatePosition still targets whatever document is open", async () => {
    useReaderStore.setState({ documents: [docA, docB], currentDocId: docB.id, currentDoc: docB });
    const savedB = { ...docB, position_sentence_id: "b1:s0", position_offset_s: 0 };
    const fetchMock = vi.fn(async (url: string) => {
      expect(url).toBe("/api/docs/doc-b/position");
      return new Response(JSON.stringify(savedB), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().updatePosition({
      position_sentence_id: "b1:s0",
      position_offset_s: 0,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(useReaderStore.getState().currentDoc?.position_sentence_id).toBe("b1:s0");
  });

  it("does nothing when there's no open document", async () => {
    const fetchMock = vi.fn();
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().updatePosition({
      position_sentence_id: "b1:s0",
      position_offset_s: 0,
    });

    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("position saves on page unload", () => {
  const originalFetch = globalThis.fetch;
  const docA: Document = { ...baseDoc, id: "doc-a", status: "ready" };

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("passes keepalive through so the browser finishes the PUT after unload", async () => {
    // Without `keepalive` the browser is free to cancel a fetch started from
    // `beforeunload` -- i.e. exactly the save that records where you were
    // when you closed the tab.
    useReaderStore.setState({ documents: [docA], currentDocId: docA.id, currentDoc: docA });
    const inits: (RequestInit | undefined)[] = [];
    globalThis.fetch = vi.fn(async (_url: string, init?: RequestInit) => {
      inits.push(init);
      return new Response(JSON.stringify(docA), { status: 200 });
    }) as unknown as typeof fetch;

    await useReaderStore.getState().updateDocumentPositionById(
      docA.id,
      { position_sentence_id: "b1:s0", position_offset_s: 4 },
      { keepalive: true },
    );
    await useReaderStore.getState().updateDocumentPositionById(docA.id, {
      position_sentence_id: "b1:s0",
      position_offset_s: 4,
    });

    expect(inits[0]?.keepalive).toBe(true);
    expect(inits[1]?.keepalive).toBeUndefined();
  });
});

describe("generation queue (M11)", () => {
  const originalFetch = globalThis.fetch;

  function testGenerationState(overrides: Partial<GenerationState> = {}): GenerationState {
    return {
          paused: false,
      vram_pressure: false,
      downloads_paused: false,
      can_prepare_now: true,
      listened_doc_id: null,
      active_doc_id: "doc-a",
      playing_doc_id: null,
      items: [
        {
          doc_id: "doc-a",
          title: "A",
          position: 0,
          state: "generating" as const,
          engine_id: "kokoro",
          voice_id: "af_heart",
          total: 10,
          ready: 3,
          failed: 0,
          fraction: 0.3,
          remaining: 7,
          eta_s: 60,
          waits_for_voice: false,
        },
      ],
      playing_item: null,
      rate_chunks_per_s: 0.5,
      remaining_total: 7,
      eta_s: 60,
      ...overrides,
    };
  }

  beforeEach(resetStore);

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  it("refreshGeneration GETs /api/generation and stores the result", async () => {
    const state = testGenerationState();
    globalThis.fetch = vi.fn(async (url: string) => {
      expect(url).toBe("/api/generation");
      return new Response(JSON.stringify(state), { status: 200 });
    }) as unknown as typeof fetch;

    await useReaderStore.getState().refreshGeneration();

    expect(useReaderStore.getState().generation).toEqual(state);
  });

  it("refreshGeneration swallows a failed fetch, leaving prior data in place", async () => {
    const state = testGenerationState();
    useReaderStore.setState({ generation: state });
    globalThis.fetch = vi.fn(async () => new Response("boom", { status: 500 })) as unknown as typeof fetch;

    await expect(useReaderStore.getState().refreshGeneration()).resolves.toBeUndefined();
    expect(useReaderStore.getState().generation).toEqual(state);
  });

  it("applyGenerationState replaces generation wholesale (the SSE-payload path)", () => {
    const state = testGenerationState();
    useReaderStore.getState().applyGenerationState(state);
    expect(useReaderStore.getState().generation).toEqual(state);
  });

  it("enqueueGeneration POSTs, folds the returned state in, and flips the doc's background_synthesis", async () => {
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-a", background_synthesis: false }] });
    const state = testGenerationState();
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(url).toBe("/api/generation/queue");
      expect(init?.method).toBe("POST");
      expect(JSON.parse(String(init?.body))).toEqual({ doc_id: "doc-a" });
      return new Response(JSON.stringify(state), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().enqueueGeneration("doc-a");

    expect(fetchMock).toHaveBeenCalledOnce();
    expect(useReaderStore.getState().generation).toEqual(state);
    expect(useReaderStore.getState().documents[0].background_synthesis).toBe(true);
  });

  it("enqueueGeneration from the reading position on says so and marks where it starts", async () => {
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-a", position_sentence_id: "b4:s2" }] });
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({ doc_id: "doc-a", from_position: true });
      return new Response(JSON.stringify(testGenerationState()), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    await useReaderStore.getState().enqueueGeneration("doc-a", undefined, true);
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(useReaderStore.getState().documents[0].prepare_from_sentence_id).toBe("b4:s2");
  });

  it("enqueueGeneration with position: 0 ('Generate next') sends it in the body", async () => {
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-a" }] });
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({ doc_id: "doc-a", position: 0 });
      return new Response(JSON.stringify(testGenerationState()), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().enqueueGeneration("doc-a", 0);

    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it("dequeueGeneration DELETEs, folds the returned state in, and flips background_synthesis off", async () => {
    useReaderStore.setState({ documents: [{ ...baseDoc, id: "doc-a", background_synthesis: true }] });
    const state = testGenerationState({ items: [] });
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(url).toBe("/api/generation/queue/doc-a");
      expect(init?.method).toBe("DELETE");
      return new Response(JSON.stringify(state), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().dequeueGeneration("doc-a");

    expect(useReaderStore.getState().generation).toEqual(state);
    expect(useReaderStore.getState().documents[0].background_synthesis).toBe(false);
  });

  it("reorderGeneration POSTs the full id order and folds the returned state in", async () => {
    const state = testGenerationState();
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      expect(url).toBe("/api/generation/order");
      expect(JSON.parse(String(init?.body))).toEqual({ doc_ids: ["doc-b", "doc-a"] });
      return new Response(JSON.stringify(state), { status: 200 });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await useReaderStore.getState().reorderGeneration(["doc-b", "doc-a"]);

    expect(useReaderStore.getState().generation).toEqual(state);
  });
});

describe("requestRecenter", () => {
  it("bumps recenterNonce once per call, so repeated presses each re-trigger TextView", () => {
    useReaderStore.setState({ recenterNonce: 0 });
    useReaderStore.getState().requestRecenter();
    expect(useReaderStore.getState().recenterNonce).toBe(1);
    useReaderStore.getState().requestRecenter();
    expect(useReaderStore.getState().recenterNonce).toBe(2);
  });
});

describe('documents that were only opened (ephemeral)', () => {
  const originalFetch = globalThis.fetch;
  const opened: Document = { ...baseDoc, id: "doc-once", status: "ready", ephemeral: true };
  const kept: Document = { ...baseDoc, id: "doc-kept", status: "extracting" };
  let calls: { url: string; method: string }[];

  beforeEach(() => {
    resetStore();
    useReaderStore.setState({
      documents: [opened, kept],
      currentDocId: opened.id,
      currentDoc: opened,
    });
    calls = [];
    globalThis.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, method: init?.method ?? "GET" });
      if (init?.method === "DELETE") return new Response(null, { status: 204 });
      return new Response(JSON.stringify(kept), { status: 200 });
    }) as unknown as typeof fetch;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
  });

  const deletes = () => calls.filter((c) => c.method === "DELETE").map((c) => c.url);

  it("stay when they are closed or another book is opened", async () => {
    await useReaderStore.getState().openDocument(kept.id);
    await useReaderStore.getState().openDocument(opened.id);
    useReaderStore.getState().closeDocument();
    expect(deletes()).toEqual([]);
    expect(useReaderStore.getState().documents.map((d) => d.id)).toEqual([opened.id, kept.id]);
  });

  it("adds one to the library folder, or just keeps it without a folder", async () => {
    const posts = () => calls.filter((c) => c.method !== "GET").map((c) => `${c.method} ${c.url}`);
    useReaderStore.setState({ settings: { library_folder_path: "/b" } as never });
    await useReaderStore.getState().keepDocument(opened.id);
    useReaderStore.setState({ settings: { library_folder_path: null } as never });
    await useReaderStore.getState().keepDocument(opened.id);
    expect(posts()).toEqual([`POST /api/docs/${opened.id}/to-library`, `PATCH /api/docs/${opened.id}/settings`]);
  });

  it("the player's late position save for a forgotten one is skipped, not 404'd", async () => {
    await useReaderStore.getState().removeDocument(opened.id);
    await useReaderStore
      .getState()
      .updateDocumentPositionById(opened.id, { position_sentence_id: "b1:s0", position_offset_s: 0 });
    expect(deletes()).toEqual([`/api/docs/${opened.id}`]);
    expect(calls.filter((c) => c.method === "PUT")).toEqual([]);
  });
});

describe("setSidebarCollapsed", () => {
  afterEach(() => {
    window.localStorage.clear();
    useReaderStore.setState({ sidebarCollapsed: false });
  });

  it("updates the flag, persists it, and is independent of focusMode", () => {
    useReaderStore.getState().setSidebarCollapsed(true);
    expect(useReaderStore.getState().sidebarCollapsed).toBe(true);
    expect(useReaderStore.getState().focusMode).toBe(false);
    expect(window.localStorage.getItem("panels.sidebarCollapsed")).toBe("1");
    useReaderStore.getState().setSidebarCollapsed(false);
    expect(window.localStorage.getItem("panels.sidebarCollapsed")).toBe("0");
  });
});

// `doc.position` -- another client (the phone) pushed a reading position.
describe("onDocPosition", () => {
  beforeEach(resetStore);
  beforeEach(resetOwnPositionWrite);

  it("patches the position fields on the matching document only and leaves the open reader alone", () => {
    const a = { ...baseDoc, id: "doc-a", status: "ready" as const, reading_progress: 0.1 };
    const b = { ...baseDoc, id: "doc-b", status: "ready" as const, reading_progress: 0.2 };
    useReaderStore.setState({ documents: [a, b], currentDocId: "doc-a", currentChapterId: "c1" });

    useReaderStore.getState().onDocPosition({
      doc_id: "doc-a",
      position_sentence_id: "b4:s2",
      position_offset_s: 3.5,
      reading_progress: 0.6,
      finished: false,
      last_active_at: "2026-11-16T10:00:00Z",
    });

    const st = useReaderStore.getState();
    expect(st.documents.find((d) => d.id === "doc-a")).toEqual({
      ...a,
      position_sentence_id: "b4:s2",
      position_offset_s: 3.5,
      reading_progress: 0.6,
      finished: false,
      last_active_at: "2026-11-16T10:00:00Z",
    });
    expect(st.documents.find((d) => d.id === "doc-b")).toEqual(b);
    // The open reader's own state is untouched.
    expect(st.currentDocId).toBe("doc-a");
    expect(st.currentChapterId).toBe("c1");
  });

  it("also patches currentDoc when the event is for the open document, and publishes the event", () => {
    const a = { ...baseDoc, id: "doc-a", status: "ready" as const };
    useReaderStore.setState({ documents: [a], currentDocId: "doc-a", currentDoc: a });
    const evt = {
      doc_id: "doc-a",
      position_sentence_id: "b4:s2",
      position_offset_s: 3.5,
      reading_progress: 0.6,
      finished: false,
      last_active_at: null,
    };
    useReaderStore.getState().onDocPosition(evt);
    const st = useReaderStore.getState();
    expect(st.currentDoc?.position_sentence_id).toBe("b4:s2");
    expect(st.currentDoc?.position_offset_s).toBe(3.5);
    expect(st.lastDocPositionEvent).toBe(evt);
  });

  it("takes the echo of its own save also with no book open: the phone is followed after it", async () => {
    const put = vi.spyOn(await import("../api/client"), "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
    useReaderStore.setState({ currentDoc: null, currentDocId: null, lastDocPositionEvent: null });
    const evt = (sid: string) => ({
      doc_id: "doc-a", position_sentence_id: sid, position_offset_s: 1, reading_progress: 0.5, finished: false, last_active_at: null,
    });
    // Saved as the book closes; its echo comes when no player is there.
    await useReaderStore.getState().updateDocumentPositionById("doc-a", { position_sentence_id: "s1", position_offset_s: 1 });
    useReaderStore.getState().onDocPosition(evt("s1"));
    expect(useReaderStore.getState().lastDocPositionEvent).toBeNull();
    // Opened again at once, and the phone reads on.
    const phones = evt("s2");
    useReaderStore.getState().onDocPosition(phones);
    expect(useReaderStore.getState().lastDocPositionEvent).toBe(phones);
    put.mockRestore();
  });

  it("doesn't wait for an echo when the api kept the phone's newer place", async () => {
    const put = vi.spyOn(await import("../api/client"), "updateDocumentPosition").mockResolvedValue({ id: "doc-a", position_sentence_id: "s5", position_offset_s: 0 } as never);
    useReaderStore.setState({ currentDoc: null, currentDocId: null, lastDocPositionEvent: null });
    await useReaderStore.getState().updateDocumentPositionById("doc-a", { position_sentence_id: "s1", position_offset_s: 1, age_s: 60 });
    const phones = { doc_id: "doc-a", position_sentence_id: "s6", position_offset_s: 1, reading_progress: 0.5, finished: false, last_active_at: null };
    useReaderStore.getState().onDocPosition(phones);
    expect(useReaderStore.getState().lastDocPositionEvent).toBe(phones);
    put.mockRestore();
  });

  it("doesn't wait for an echo that was lost with the events connection, also with no book open", async () => {
    const client = await import("../api/client");
    const put = vi.spyOn(client, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
    const list = vi.spyOn(client, "listDocuments").mockResolvedValue([]);
    useReaderStore.setState({ currentDoc: null, currentDocId: null, lastDocPositionEvent: null });
    await useReaderStore.getState().updateDocumentPositionById("doc-a", { position_sentence_id: "s1", position_offset_s: 1 });
    eventsBack();
    expect(list).toHaveBeenCalled(); // the cards catch up
    const phones = { doc_id: "doc-a", position_sentence_id: "s2", position_offset_s: 1, reading_progress: 0.5, finished: false, last_active_at: null };
    useReaderStore.getState().onDocPosition(phones);
    expect(useReaderStore.getState().lastDocPositionEvent).toBe(phones);
    put.mockRestore();
    list.mockRestore();
  });

  it("takes the api's word again, also after its clock was set back", async () => {
    const client = await import("../api/client");
    const at = (last_active_at: string, s: string) => ({ position_sentence_id: s, position_offset_s: 1, reading_progress: 0.5, finished: false, last_active_at });
    useReaderStore.getState().onDocPosition({ doc_id: "doc-a", ...at("2026-12-30T11:00:00+00:00", "s1") });
    const newest = { ...baseDoc, id: "doc-a", ...at("2026-12-30T10:10:00+00:00", "s2") };
    const list = vi.spyOn(client, "listDocuments").mockResolvedValue([newest]);
    eventsBack();
    await vi.waitFor(() => expect(useReaderStore.getState().documents[0]?.position_sentence_id).toBe("s2"));
    list.mockRestore();
  });

  it("still knows the echo of a save that was under way when the connection came back", async () => {
    const client = await import("../api/client");
    let answer!: (d: Document) => void;
    const put = vi.spyOn(client, "updateDocumentPosition").mockReturnValue(new Promise((r) => (answer = r)));
    const list = vi.spyOn(client, "listDocuments").mockResolvedValue([]);
    useReaderStore.setState({ currentDoc: null, currentDocId: null, lastDocPositionEvent: null });
    const own = { position_sentence_id: "s1", position_offset_s: 1 };
    const saving = useReaderStore.getState().updateDocumentPositionById("doc-a", own);
    eventsBack();
    useReaderStore.getState().onDocPosition({ doc_id: "doc-a", ...own, reading_progress: 0.5, finished: false, last_active_at: null });
    expect(useReaderStore.getState().lastDocPositionEvent).toBeNull();
    answer({ ...baseDoc, id: "doc-a", ...own });
    await saving;
    put.mockRestore();
    list.mockRestore();
  });

  it("knows the echo of a save that took the api longer than ten seconds", async () => {
    vi.useFakeTimers();
    const client = await import("../api/client");
    let answer!: (d: Document) => void;
    const put = vi.spyOn(client, "updateDocumentPosition").mockReturnValue(new Promise((r) => (answer = r)));
    useReaderStore.setState({ currentDoc: null, currentDocId: null, lastDocPositionEvent: null });
    const own = { position_sentence_id: "s1", position_offset_s: 1 };
    const saving = useReaderStore.getState().updateDocumentPositionById("doc-a", own);
    vi.advanceTimersByTime(12_000);
    useReaderStore.getState().onDocPosition({ doc_id: "doc-a", ...own, reading_progress: 0.5, finished: false, last_active_at: null });
    expect(useReaderStore.getState().lastDocPositionEvent).toBeNull();
    answer({ ...baseDoc, id: "doc-a", ...own });
    await saving;
    vi.useRealTimers();
    put.mockRestore();
  });

  it("does not wait long for the echo of such a save when it was lost", async () => {
    vi.useFakeTimers();
    const client = await import("../api/client");
    let answer!: (d: Document) => void;
    const put = vi.spyOn(client, "updateDocumentPosition").mockReturnValue(new Promise((r) => (answer = r)));
    const list = vi.spyOn(client, "listDocuments").mockResolvedValue([]);
    useReaderStore.setState({ currentDoc: null, currentDocId: null, lastDocPositionEvent: null });
    const own = { position_sentence_id: "s1", position_offset_s: 1 };
    const saving = useReaderStore.getState().updateDocumentPositionById("doc-a", own);
    eventsBack();
    answer({ ...baseDoc, id: "doc-a", ...own });
    await saving;
    vi.advanceTimersByTime(2100);
    const phones = { doc_id: "doc-a", position_sentence_id: "s2", position_offset_s: 1, reading_progress: 0.5, finished: false, last_active_at: null };
    useReaderStore.getState().onDocPosition(phones);
    expect(useReaderStore.getState().lastDocPositionEvent).toBe(phones);
    vi.useRealTimers();
    put.mockRestore();
    list.mockRestore();
  });
});

// The phone's place comes in while an answer from before it is on its way.
describe("a place heard of while the api's answer was on its way", () => {
  beforeEach(resetStore);
  beforeEach(resetOwnPositionWrite);
  afterEach(() => vi.restoreAllMocks());
  const old = { ...baseDoc, id: "doc-a", status: "ready" as const, position_sentence_id: "s1", last_active_at: "2026-12-30T10:00:00+00:00" };
  const phones = {
    doc_id: "doc-a", position_sentence_id: "s9", position_offset_s: 2, reading_progress: 0.6, finished: false,
    last_active_at: "2026-12-30T11:00:00+00:00",
  };

  it("stays on the library card", async () => {
    const client = await import("../api/client");
    let answer!: (docs: Document[]) => void;
    vi.spyOn(client, "listDocuments").mockReturnValue(new Promise((r) => (answer = r)));
    const loading = useReaderStore.getState().loadLibrary();
    useReaderStore.getState().onDocPosition(phones);
    answer([old]);
    await loading;
    expect(useReaderStore.getState().documents[0]).toMatchObject({ position_sentence_id: "s9", reading_progress: 0.6 });
  });

  it("is where the book opens, unless the answer is newer", async () => {
    const client = await import("../api/client");
    let answer!: (doc: Document) => void;
    vi.spyOn(client, "getDocument").mockImplementation(() => new Promise((r) => (answer = r)));
    vi.spyOn(client, "getDocumentText").mockResolvedValue({ chapters: [] } as unknown as DocumentText);
    vi.spyOn(client, "getDocumentChunks").mockResolvedValue({ chunks: [], readiness: {} } as never);
    let opening = useReaderStore.getState().openDocument("doc-a");
    useReaderStore.getState().onDocPosition(phones);
    answer(old);
    await opening;
    expect(useReaderStore.getState().currentDoc?.position_sentence_id).toBe("s9");
    opening = useReaderStore.getState().openDocument("doc-a");
    answer({ ...old, position_sentence_id: "s12", last_active_at: "2026-12-30T12:00:00+00:00" });
    await opening;
    expect(useReaderStore.getState().currentDoc?.position_sentence_id).toBe("s12");
  });
});

describe("an open book that was only opened, and is in the library since", () => {
  beforeEach(resetStore);
  afterEach(() => vi.restoreAllMocks());
  const once = { ...baseDoc, id: "doc-a", status: "ready" as const, ephemeral: true, position_sentence_id: "s5" };
  const added = { ...once, ephemeral: false, position_sentence_id: "s1" };

  it("is no longer said not to be, after a refresh or adding its file", async () => {
    const client = await import("../api/client");
    vi.spyOn(client, "listDocuments").mockResolvedValue([added]);
    vi.spyOn(client, "uploadDocument").mockResolvedValue(added);
    for (const act of [() => useReaderStore.getState().loadLibrary(), () => useReaderStore.getState().uploadAndTrack(new File(["x"], "a.pdf"))]) {
      useReaderStore.setState({ currentDocId: "doc-a", currentDoc: once });
      await act();
      // Only that: the place on screen stays.
      expect(useReaderStore.getState().currentDoc).toMatchObject({ ephemeral: false, position_sentence_id: "s5" });
    }
  });

  it("stays as it is while it isn't, also when an older list comes in late", async () => {
    const client = await import("../api/client");
    vi.spyOn(client, "listDocuments").mockResolvedValue([once]);
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: once });
    await useReaderStore.getState().loadLibrary();
    expect(useReaderStore.getState().currentDoc).toBe(once);
    const kept = { ...once, ephemeral: false };
    useReaderStore.setState({ currentDoc: kept });
    await useReaderStore.getState().loadLibrary();
    expect(useReaderStore.getState().currentDoc).toBe(kept);
  });
});

describe("an open book that is changed on the phone or with the command", () => {
  beforeEach(resetStore);
  beforeEach(resetOwnPositionWrite);
  afterEach(() => vi.restoreAllMocks());
  const open = { ...baseDoc, id: "doc-a", status: "ready" as const, engine_id: "kokoro", voice_id: "af_heart", position_sentence_id: "s5" };
  const load = () => useReaderStore.getState().loadLibrary();

  it("takes over its voice, title and finished, and keeps its place", async () => {
    const client = await import("../api/client");
    vi.spyOn(client, "listDocuments").mockResolvedValue([{ ...open, voice_id: "bm_lewis", title: "New", finished: true, position_sentence_id: "s1" }]);
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: open });
    await load();
    expect(useReaderStore.getState().currentDoc).toEqual({ ...open, voice_id: "bm_lewis", title: "New", finished: true });
  });

  it("keeps a voice chosen here while the list was on its way", async () => {
    const client = await import("../api/client");
    let answer!: (docs: Document[]) => void;
    vi.spyOn(client, "listDocuments").mockReturnValue(new Promise((r) => (answer = r)));
    vi.spyOn(client, "updateDocumentSettings").mockResolvedValue({ ...open, voice_id: "bm_lewis" });
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: open });
    const loading = load();
    await useReaderStore.getState().updateSettings({ voice_id: "bm_lewis" });
    answer([open]);
    await loading;
    expect(useReaderStore.getState().currentDoc?.voice_id).toBe("bm_lewis");
  });

  it("knows what the narrator leaves out when a recording is chosen", async () => {
    const client = await import("../api/client");
    const part = { id: "c1", skipped: false } as never;
    vi.spyOn(client, "listDocuments").mockResolvedValue([{ ...open, engine_id: "recording", voice_id: "rec-1" }]);
    vi.spyOn(client, "getDocumentChunks").mockResolvedValue({ chunks: [{ id: "c1", skipped: true }], readiness: {} } as never);
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: open, text: { chapters: [] } as unknown as DocumentText, chunks: [part] });
    await load();
    expect(useReaderStore.getState().chunks[0].skipped).toBe(true);
  });

  it("is read in again in its new language", async () => {
    const client = await import("../api/client");
    const dutch = { ...open, language: "nl", language_override: "nl" };
    vi.spyOn(client, "listDocuments").mockResolvedValue([dutch]);
    vi.spyOn(client, "getDocument").mockResolvedValue(dutch);
    vi.spyOn(client, "getDocumentText").mockResolvedValue({ chapters: [] } as unknown as DocumentText);
    const chunks = vi.spyOn(client, "getDocumentChunks").mockResolvedValue({ chunks: [], readiness: {} } as never);
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: open });
    await load();
    expect(chunks).toHaveBeenCalledTimes(1);
    expect(useReaderStore.getState().currentDoc?.language).toBe("nl");
  });
});

describe("openDocument failure and retry", () => {
  beforeEach(() => {
    resetStore();
    vi.restoreAllMocks();
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("a hung request times out into openError, and Try again succeeds", async () => {
    vi.useFakeTimers();
    // First attempt: fetch never settles unless aborted.
    const hung = vi.fn((_p: string, init?: RequestInit) =>
      new Promise<Response>((_res, rej) => {
        init?.signal?.addEventListener("abort", () => rej(new DOMException("aborted", "AbortError")));
      }),
    );
    vi.stubGlobal("fetch", hung);
    const p = useReaderStore.getState().openDocument("doc-a");
    expect(useReaderStore.getState().docLoading).toBe(true);
    await vi.advanceTimersByTimeAsync(30_001);
    await p;
    let s = useReaderStore.getState();
    expect(s.docLoading).toBe(false);
    expect(s.openError).toBe("Kotoba's engine didn't respond in time.");
    expect(s.currentDocId).toBe("doc-a");

    // Retry (ensureOpen sees the errored attempt) with a healthy api.
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ ...baseDoc, status: "failed" }), { status: 200 })),
    );
    await useReaderStore.getState().ensureOpen("doc-a");
    s = useReaderStore.getState();
    expect(s.openError).toBeNull();
    expect(s.docLoading).toBe(false);
    expect(s.currentDoc?.id).toBe("doc-a");
  });

  it("ensureOpen is a no-op for a fresh in-flight load but retries one stuck past the timeout", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", fetchMock);
    void useReaderStore.getState().openDocument("doc-a");
    await useReaderStore.getState().ensureOpen("doc-a");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    vi.setSystemTime(Date.now() + 31_000);
    void useReaderStore.getState().ensureOpen("doc-a");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("a server error message becomes openError", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "database is locked" }), { status: 500 })));
    await useReaderStore.getState().openDocument("doc-a");
    expect(useReaderStore.getState().openError).toBe("database is locked");
  });
});

describe("onDocPreview", () => {
  beforeEach(resetStore);
  afterEach(() => vi.unstubAllGlobals());

  const serve = (doc: Document) =>
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(doc), { headers: { "Content-Type": "application/json" } })));

  it("fills in the cover and title, but not a status that has moved on", async () => {
    useReaderStore.setState({ documents: [{ ...baseDoc, title: "file", status: "ready" }] });
    serve({ ...baseDoc, title: "Real", author: "Someone", status: "uploaded", has_cover: true, cover_version: 5 });
    await useReaderStore.getState().onDocPreview("doc-a");
    expect(useReaderStore.getState().documents).toEqual([
      expect.objectContaining({ title: "Real", author: "Someone", status: "ready", has_cover: true, cover_version: 5 }),
    ]);
  });

  it("adds a book the list doesn't have yet, newest first", async () => {
    const at = (id: string, created_at: string) => ({ ...baseDoc, id, created_at });
    useReaderStore.setState({ documents: [at("new", "2026-03-01"), at("old", "2026-01-01")] });
    serve(at("mid", "2026-02-01"));
    await useReaderStore.getState().onDocPreview("mid");
    expect(useReaderStore.getState().documents.map((d) => d.id)).toEqual(["new", "mid", "old"]);
  });
});

describe("opening a book whose text isn't read yet", () => {
  beforeEach(resetStore);
  afterEach(() => vi.unstubAllGlobals());

  const open = async (status: Document["status"]) => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      return init?.method === "POST"
        ? new Response(null, { status: 204 })
        : new Response(JSON.stringify({ ...baseDoc, status }));
    }));
    useReaderStore.setState({ extraction: { stage: "blocks", pct: 40 } }); // the book that was open before
    await useReaderStore.getState().openDocument("doc-a");
    return calls;
  };

  it("moves it to the front of the line", async () => {
    expect(await open("uploaded")).toContain("POST /api/docs/doc-a/read-next");
    expect(useReaderStore.getState().extraction).toBeNull();
  });

  it("asks nothing for a failed one", async () => {
    expect(await open("failed")).toEqual(["GET /api/docs/doc-a"]);
  });
});
