/**
 * `download.ts` tests -- pure-core math with plain data (no fetch/caches/
 * indexedDB at all), plus the thin-shell orchestration (`downloadBook`/
 * `getBookCoverage`/`clearBookDownload`) exercised against hand-rolled
 * in-memory fakes of `CacheLike`/`ManifestStore`/`fetch`, in the same
 * spirit as `queue.test.ts`/`db.test.ts`. No real Cache Storage, no real
 * IndexedDB, no real network, no `data/docs/` on disk anywhere here.
 */
import { describe, expect, it } from "vitest";
import type { Chapter, ChunkAudioStatus, Chunk, ChunksResponse, Document, DocumentText } from "../../src/api/types";
import type { ManifestRecord } from "./db";
import { NETWORK_BYPASS_PARAM } from "./routes";
import {
  chunkAudioPaths,
  chunkIsCached,
  clearBookDownload,
  computeBookCoverage,
  computeChapterCoverage,
  describeChapterCoverage,
  downloadBook,
  downloadableChunkIds,
  fnv1aHash,
  getBookCoverage,
  pathSetFromCacheKeys,
  pendingChunkIds,
  shouldOverwriteChunksJson,
  tripleFromDocument,
  triplesEqual,
  urlPathAndQuery,
  verifyChunkJson,
  verifyChunkOpusBytes,
  type CacheLike,
  type DownloadDeps,
  type ManifestStore,
} from "./download";

// ---------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------

function testDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-1",
    title: "Foundation",
    filename: "foundation.pdf",
    format: "pdf",
    page_count: 10,
    status: "ready",
    error: null,
    created_at: "2026-09-08T12:00:00Z",
    engine_id: "kokoro",
    voice_id: "af_heart",
    speed: 1.0,
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    position_sentence_id: null,
    position_offset_s: 0,
    total_words: null,
    library_book_id: null,
    has_cover: false,
    reading_progress: null,
    background_synthesis: false,
    finished: false,
    deleted_at: null,
    ...overrides,
  };
}

function makeChunk(id: string, index: number, chapterId: string, textHash = `hash-${id}`): Chunk {
  return {
    id,
    index,
    chapter_id: chapterId,
    block_id: `b-${id}`,
    sentence_ids: [`${id}-s1`],
    char_start: index * 100,
    char_end: index * 100 + 50,
    text: `text ${id}`,
    normalized_text: `text ${id}`,
    text_hash: textHash,
    gap_before_ms: 0,
    is_heading: false,
  };
}

const CHAPTERS: Chapter[] = [
  { id: "ch1", index: 0, title: "Chapter 1", level: 1, start_page: 1, block_ids: [] },
  { id: "ch2", index: 1, title: "Chapter 2", level: 1, start_page: 5, block_ids: [] },
];

const CHUNKS: Chunk[] = [
  makeChunk("c0", 0, "ch1"),
  makeChunk("c1", 1, "ch1"),
  makeChunk("c2", 2, "ch2"),
  makeChunk("c3", 3, "ch2"),
];

// ---------------------------------------------------------------------
// Pure core
// ---------------------------------------------------------------------

describe("tripleFromDocument / triplesEqual", () => {
  it("reads (engine, voice) off the document, but ALWAYS pins speed to PLAYBACK_AUDIO_SPEED (M8: client-side stretch, not doc.speed)", () => {
    const doc = testDoc({ engine_id: "kokoro", voice_id: "af_heart", speed: 1.5 });
    expect(tripleFromDocument(doc)).toEqual({ engineId: "kokoro", voiceId: "af_heart", speed: 1.0 });
  });

  it("is null when engine or voice isn't configured yet", () => {
    expect(tripleFromDocument(testDoc({ engine_id: null }))).toBeNull();
    expect(tripleFromDocument(testDoc({ voice_id: null }))).toBeNull();
  });

  it("compares triples by value, tolerant of float noise in speed", () => {
    const a = { engineId: "kokoro", voiceId: "af_heart", speed: 1.2999999999 };
    const b = { engineId: "kokoro", voiceId: "af_heart", speed: 1.3 };
    expect(triplesEqual(a, b)).toBe(true);
    expect(triplesEqual(a, { ...b, voiceId: "af_bella" })).toBe(false);
    expect(triplesEqual(null, null)).toBe(true);
    expect(triplesEqual(a, null)).toBe(false);
  });
});

describe("downloadableChunkIds / pendingChunkIds", () => {
  it("includes ready AND degraded, excludes pending/synthesizing/failed", () => {
    const readiness: Record<string, ChunkAudioStatus> = {
      c0: "ready",
      c1: "degraded",
      c2: "pending",
      c3: "failed",
    };
    expect(downloadableChunkIds(CHUNKS, readiness)).toEqual(["c0", "c1"]);
  });

  it("pendingChunkIds is a plain set difference", () => {
    expect(pendingChunkIds(["c0", "c1", "c2"], new Set(["c1"]))).toEqual(["c0", "c2"]);
  });
});

describe("urlPathAndQuery / cache-key matching (chunkIsCached)", () => {
  it("strips scheme+host from an absolute URL", () => {
    expect(urlPathAndQuery("https://arch-server.example/api/docs/doc-1/chunks")).toBe("/api/docs/doc-1/chunks");
  });

  it("leaves a relative URL unchanged", () => {
    expect(urlPathAndQuery("/api/docs/doc-1/chunks")).toBe("/api/docs/doc-1/chunks");
  });

  it("chunkAudioPaths matches exactly what playback's audioUrl() builds (no marker, e/v/s intact)", () => {
    const { opus, json } = chunkAudioPaths("doc-1", "c0", { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 });
    expect(opus).toBe("/api/docs/doc-1/audio/c0.opus?e=kokoro&v=af_heart&s=1.0");
    expect(json).toBe("/api/docs/doc-1/audio/c0.json?e=kokoro&v=af_heart&s=1.0");
    expect(opus).not.toContain(NETWORK_BYPASS_PARAM);
  });

  it("chunkIsCached requires BOTH opus and json present", () => {
    const triple = { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 };
    const { opus, json } = chunkAudioPaths("doc-1", "c0", triple);
    expect(chunkIsCached(new Set([opus, json]), "doc-1", "c0", triple)).toBe(true);
    expect(chunkIsCached(new Set([opus]), "doc-1", "c0", triple)).toBe(false);
    expect(chunkIsCached(new Set(), "doc-1", "c0", triple)).toBe(false);
  });

  it("pathSetFromCacheKeys normalizes absolute Cache.keys() URLs for comparison against relative builder output", () => {
    const triple = { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 };
    const { opus, json } = chunkAudioPaths("doc-1", "c0", triple);
    const keys = [{ url: `https://arch-server.example${opus}` }, { url: `https://arch-server.example${json}` }];
    const paths = pathSetFromCacheKeys(keys);
    expect(chunkIsCached(paths, "doc-1", "c0", triple)).toBe(true);
  });
});

describe("verifyChunkJson (the text_hash staleness check)", () => {
  it("passes when the sidecar's text_hash matches", () => {
    expect(verifyChunkJson(JSON.stringify({ text_hash: "abc" }), "abc")).toEqual({ ok: true });
  });

  it("fails on a text_hash mismatch -- the re-extraction case", () => {
    const result = verifyChunkJson(JSON.stringify({ text_hash: "old" }), "new");
    expect(result.ok).toBe(false);
    expect(result.reason).toMatch(/mismatch/);
  });

  it("fails when the JSON doesn't parse", () => {
    expect(verifyChunkJson("{not json", "abc").ok).toBe(false);
  });

  it("fails when text_hash is missing entirely", () => {
    expect(verifyChunkJson(JSON.stringify({ words: [] }), "abc").ok).toBe(false);
  });
});

describe("verifyChunkOpusBytes", () => {
  it("rejects an empty body", () => {
    expect(verifyChunkOpusBytes(0).ok).toBe(false);
  });
  it("accepts any non-zero length -- no audio checksums", () => {
    expect(verifyChunkOpusBytes(1).ok).toBe(true);
    expect(verifyChunkOpusBytes(50_000).ok).toBe(true);
  });
});

describe("fnv1aHash", () => {
  it("is deterministic", () => {
    expect(fnv1aHash("hello")).toBe(fnv1aHash("hello"));
  });
  it("differs for different input", () => {
    expect(fnv1aHash("hello")).not.toBe(fnv1aHash("hellp"));
  });
});

describe("shouldOverwriteChunksJson (internal consistency over freshness)", () => {
  it("overwrites when nothing was verified before", () => {
    expect(shouldOverwriteChunksJson(null, "new-hash", false)).toBe(true);
    expect(shouldOverwriteChunksJson(null, "new-hash", true)).toBe(true);
  });
  it("overwrites when the hash is unchanged", () => {
    expect(shouldOverwriteChunksJson("h", "h", true)).toBe(true);
  });
  it("refuses to overwrite a changed hash when audio is already downloaded", () => {
    expect(shouldOverwriteChunksJson("old", "new", true)).toBe(false);
  });
  it("allows overwriting a changed hash when nothing is downloaded yet", () => {
    expect(shouldOverwriteChunksJson("old", "new", false)).toBe(true);
  });
});

describe("coverage math", () => {
  it("computeChapterCoverage counts per chapter", () => {
    const result = computeChapterCoverage(CHAPTERS, CHUNKS, new Set(["c0", "c1", "c2"]));
    expect(result).toEqual([
      { chapterId: "ch1", index: 0, title: "Chapter 1", total: 2, downloaded: 2, complete: true },
      { chapterId: "ch2", index: 1, title: "Chapter 2", total: 2, downloaded: 1, complete: false },
    ]);
  });

  it("computeBookCoverage reports overall fraction and per-chapter detail", () => {
    const coverage = computeBookCoverage(CHAPTERS, CHUNKS, new Set(["c0", "c1"]));
    expect(coverage.totalChunks).toBe(4);
    expect(coverage.downloadedChunks).toBe(2);
    expect(coverage.fraction).toBe(0.5);
    expect(coverage.chapters[0].complete).toBe(true);
    expect(coverage.chapters[1].complete).toBe(false);
  });

  it("a zero-chunk book is vacuously fully covered", () => {
    expect(computeBookCoverage([], [], new Set()).fraction).toBe(1);
  });

  it("describeChapterCoverage reports a contiguous prefix as a range", () => {
    const coverage = computeChapterCoverage(CHAPTERS, CHUNKS, new Set(["c0", "c1"]));
    expect(describeChapterCoverage(coverage)).toBe("Chapters 1-1 of 2");
  });

  it("describeChapterCoverage falls back to a count for non-contiguous coverage", () => {
    // ch1 incomplete, ch2 complete -- not a prefix.
    const coverage = computeChapterCoverage(CHAPTERS, CHUNKS, new Set(["c2", "c3"]));
    expect(describeChapterCoverage(coverage)).toBe("1 of 2 chapters");
  });

  it("describeChapterCoverage reports 'All N chapters' at 100%", () => {
    const coverage = computeChapterCoverage(CHAPTERS, CHUNKS, new Set(["c0", "c1", "c2", "c3"]));
    expect(describeChapterCoverage(coverage)).toBe("All 2 chapters");
  });

  it("describeChapterCoverage reports 0 of N at 0%", () => {
    const coverage = computeChapterCoverage(CHAPTERS, CHUNKS, new Set());
    expect(describeChapterCoverage(coverage)).toBe("0 of 2 chapters");
  });
});

// ---------------------------------------------------------------------
// Thin shell: downloadBook / getBookCoverage / clearBookDownload against
// in-memory fakes.
// ---------------------------------------------------------------------

function fakeResponse(status: number, opts: { json?: unknown; bytes?: number } = {}): Response {
  const text = opts.json !== undefined ? JSON.stringify(opts.json) : "";
  const bytes = opts.bytes ?? 0;
  const self = {
    ok: status >= 200 && status < 300,
    status,
    clone(): Response {
      return self as unknown as Response;
    },
    async json(): Promise<unknown> {
      return opts.json;
    },
    async text(): Promise<string> {
      return text;
    },
    async arrayBuffer(): Promise<ArrayBuffer> {
      return new ArrayBuffer(bytes);
    },
  };
  return self as unknown as Response;
}

function makeFakeCache(): CacheLike & { store: Map<string, Response> } {
  const store = new Map<string, Response>();
  return {
    store,
    async match(url) {
      return store.get(url);
    },
    async put(url, response) {
      store.set(url, response);
    },
    async keys() {
      return [...store.keys()].map((url) => ({ url }));
    },
    async delete(url) {
      return store.delete(url);
    },
  };
}

function makeFakeManifestStore(): ManifestStore & { rows: Map<string, ManifestRecord> } {
  const rows = new Map<string, ManifestRecord>();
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
  };
}

interface FakeServerOptions {
  doc?: Partial<Document>;
  chapters?: Chapter[];
  chunks?: Chunk[];
  readyChunkIds?: string[];
  degradedChunkIds?: string[];
  failedChunkIds?: string[];
  /** Override a chunk's SERVED sidecar text_hash, independent of its
   * chunks.json text_hash -- simulates a chunk that was synthesized
   * against a text that has since changed. */
  sidecarTextHashOverride?: Record<string, string>;
  hasCover?: boolean;
}

function makeFakeServer(opts: FakeServerOptions = {}) {
  const doc = testDoc(opts.doc);
  const chapters = opts.chapters ?? CHAPTERS;
  const chunks = opts.chunks ?? CHUNKS;
  const ready = new Set(opts.readyChunkIds ?? []);
  const degraded = new Set(opts.degradedChunkIds ?? []);
  const failed = new Set(opts.failedChunkIds ?? []);
  const calls: string[] = [];

  function readinessFor(chunkId: string): ChunkAudioStatus {
    if (degraded.has(chunkId)) return "degraded";
    if (ready.has(chunkId)) return "ready";
    if (failed.has(chunkId)) return "failed";
    return "pending";
  }

  async function fetchNetwork(url: string, init?: RequestInit): Promise<Response> {
    calls.push(url);
    const full = new URL(url, "http://fake.local");
    const path = full.pathname;

    if (path === `/api/docs/${doc.id}` && (!init?.method || init.method === "GET")) {
      return fakeResponse(200, { json: doc });
    }
    if (path === `/api/docs/${doc.id}/settings`) {
      return fakeResponse(200, { json: doc });
    }
    if (path === `/api/docs/${doc.id}/synthesis`) {
      const total = chunks.length;
      const readyCount = chunks.filter((c) => ready.has(c.id)).length;
      const degradedCount = chunks.filter((c) => degraded.has(c.id)).length;
      const failedCount = chunks.filter((c) => failed.has(c.id)).length;
      const pendingCount = total - readyCount - degradedCount - failedCount;
      return fakeResponse(200, {
        json: {
          engine_id: doc.engine_id,
          voice_id: doc.voice_id,
          total,
          ready: readyCount,
          degraded: degradedCount,
          failed: failedCount,
          pending: pendingCount,
          synthesizing: 0,
          fraction: total === 0 ? 1 : (readyCount + degradedCount) / total,
          per_chapter: [],
        },
      });
    }
    if (path === `/api/docs/${doc.id}/text`) {
      const text: DocumentText = { title: doc.title, page_count: doc.page_count ?? 0, chapters, blocks: [] };
      return fakeResponse(200, { json: text });
    }
    if (path === `/api/docs/${doc.id}/chunks`) {
      const readiness: Record<string, ChunkAudioStatus> = {};
      for (const c of chunks) readiness[c.id] = readinessFor(c.id);
      const resp: ChunksResponse = { chunks, readiness };
      return fakeResponse(200, { json: resp });
    }
    if (path === `/api/docs/${doc.id}/cover`) {
      return opts.hasCover ? fakeResponse(200, { bytes: 10 }) : fakeResponse(404, { json: { detail: "no cover" } });
    }
    const audioMatch = /^\/api\/docs\/[^/]+\/audio\/([^/]+)\.(opus|json)$/.exec(path);
    if (audioMatch) {
      const chunkId = audioMatch[1];
      const ext = audioMatch[2];
      const status = readinessFor(chunkId);
      if (status !== "ready" && status !== "degraded") {
        return fakeResponse(404, { json: { status: "pending" } });
      }
      const chunk = chunks.find((c) => c.id === chunkId);
      if (ext === "json") {
        const hash = opts.sidecarTextHashOverride?.[chunkId] ?? chunk?.text_hash ?? "";
        return fakeResponse(200, {
          json: {
            chunk_id: chunkId,
            engine_id: doc.engine_id,
            voice_id: doc.voice_id,
            speed: doc.speed,
            duration_s: 1,
            timing_source: "native",
            words: [],
            text_hash: hash,
            degraded: status === "degraded",
          },
        });
      }
      return fakeResponse(200, { bytes: 128 });
    }
    return fakeResponse(404, { json: { detail: "not found" } });
  }

  return { doc, calls, fetchNetwork };
}

function makeDeps(server: { fetchNetwork: DownloadDeps["fetchNetwork"] }): DownloadDeps & {
  bookCache: ReturnType<typeof makeFakeCache>;
  audioCache: ReturnType<typeof makeFakeCache>;
  manifestStore: ReturnType<typeof makeFakeManifestStore>;
} {
  return {
    fetchNetwork: server.fetchNetwork,
    bookCache: makeFakeCache(),
    audioCache: makeFakeCache(),
    manifestStore: makeFakeManifestStore(),
  };
}

describe("downloadBook", () => {
  it("caches audio under the CLEAN url (no marker) even though it fetched a MARKED one -- the cache key playback will request", async () => {
    const server = makeFakeServer({ readyChunkIds: ["c0", "c1"], failedChunkIds: ["c2", "c3"] });
    const deps = makeDeps(server);

    const outcome = await downloadBook(server.doc.id, deps);
    expect(outcome.ok).toBe(true);
    expect(outcome.chunksDownloaded).toBe(2);

    const { opus, json } = chunkAudioPaths(server.doc.id, "c0", {
      engineId: "kokoro",
      voiceId: "af_heart",
      speed: 1.0,
    });
    expect(deps.audioCache.store.has(opus)).toBe(true);
    expect(deps.audioCache.store.has(json)).toBe(true);
    // Never cached under a marked key.
    for (const key of deps.audioCache.store.keys()) {
      expect(key).not.toContain(NETWORK_BYPASS_PARAM);
    }
    // But the NETWORK fetch for it WAS marked -- that's what makes the
    // cache-only "audio" route (sw.ts's handleAudio) reachable at all.
    expect(server.calls.some((u) => u.includes(`/audio/c0.opus`) && u.includes(NETWORK_BYPASS_PARAM))).toBe(true);
  });

  it("caches text/chunks under the clean url too, marked only over the wire", async () => {
    const server = makeFakeServer({ readyChunkIds: [], failedChunkIds: ["c0", "c1", "c2", "c3"] });
    const deps = makeDeps(server);
    await downloadBook(server.doc.id, deps);

    expect(deps.bookCache.store.has(`/api/docs/${server.doc.id}/text`)).toBe(true);
    expect(deps.bookCache.store.has(`/api/docs/${server.doc.id}/chunks`)).toBe(true);
    expect(server.calls.some((u) => u.includes("/text") && u.includes(NETWORK_BYPASS_PARAM))).toBe(true);
    expect(server.calls.some((u) => u.includes("/chunks") && u.includes(NETWORK_BYPASS_PARAM))).toBe(true);
  });

  it("does not cache a chunk whose sidecar text_hash mismatches -- verification catches it", async () => {
    const server = makeFakeServer({
      readyChunkIds: ["c0"],
      failedChunkIds: ["c1", "c2", "c3"],
      sidecarTextHashOverride: { c0: "some-other-hash" }, // real chunk's hash is "hash-c0"
    });
    const deps = makeDeps(server);

    const outcome = await downloadBook(server.doc.id, deps);
    expect(outcome.chunksDownloaded).toBe(0);
    const { opus, json } = chunkAudioPaths(server.doc.id, "c0", { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 });
    expect(deps.audioCache.store.has(opus)).toBe(false);
    expect(deps.audioCache.store.has(json)).toBe(false);
  });

  it("reports true PARTIAL coverage (not overclaiming) when only some chunks are ready", async () => {
    const server = makeFakeServer({ readyChunkIds: ["c0", "c1"], failedChunkIds: ["c2", "c3"] });
    const deps = makeDeps(server);
    await downloadBook(server.doc.id, deps);

    const result = await getBookCoverage(server.doc.id, deps);
    expect(result).not.toBeNull();
    expect(result!.coverage.downloadedChunks).toBe(2);
    expect(result!.coverage.totalChunks).toBe(4);
    expect(result!.coverage.fraction).toBe(0.5);
    expect(result!.coverage.chapters[0].complete).toBe(true); // ch1: c0,c1
    expect(result!.coverage.chapters[1].complete).toBe(false); // ch2: c2,c3 not downloaded
  });

  it("resume: a second run only fetches the DELTA, not chunks already cached", async () => {
    const serverRun1 = makeFakeServer({ readyChunkIds: ["c0", "c1"], failedChunkIds: ["c2", "c3"] });
    const deps = makeDeps(serverRun1);
    await downloadBook(serverRun1.doc.id, deps);
    expect(deps.audioCache.store.size).toBe(4); // c0+c1, opus+json each

    // "Later" -- c2 has now finished synthesizing too; same underlying
    // storage (same `deps`, i.e. same browser), a fresh downloadBook call
    // (a new app session / explicit re-tap per the plan).
    const serverRun2 = makeFakeServer({ readyChunkIds: ["c0", "c1", "c2"], failedChunkIds: ["c3"] });
    const outcome2 = await downloadBook(serverRun2.doc.id, { ...deps, fetchNetwork: serverRun2.fetchNetwork });

    expect(outcome2.chunksDownloaded).toBe(3);
    // The delta fetch only ever touched c2's audio, never re-fetching c0/c1.
    const audioCalls = serverRun2.calls.filter((u) => u.includes("/audio/"));
    expect(audioCalls.some((u) => u.includes("/audio/c2."))).toBe(true);
    expect(audioCalls.some((u) => u.includes("/audio/c0."))).toBe(false);
    expect(audioCalls.some((u) => u.includes("/audio/c1."))).toBe(false);
  });

  it("coverage is derived from REAL cache presence, not a manifest flag -- a manifest claiming a chunk is downloaded but missing from the cache does not count", async () => {
    const server = makeFakeServer({ readyChunkIds: ["c0"], failedChunkIds: ["c1", "c2", "c3"] });
    const deps = makeDeps(server);
    await downloadBook(server.doc.id, deps);

    // Simulate eviction: the manifest still claims c0 is downloaded, but
    // its audio cache entries are gone (e.g. Chrome evicted the bucket).
    deps.audioCache.store.clear();

    const result = await getBookCoverage(server.doc.id, deps);
    expect(result!.coverage.downloadedChunks).toBe(0);
    expect(result!.coverage.fraction).toBe(0);
  });

  it("cancellation stops cleanly: no half-written chunk, manifest ends up 'paused'", async () => {
    const controller = new AbortController();
    const server = makeFakeServer({ readyChunkIds: ["c0", "c1", "c2", "c3"] });
    const deps = makeDeps(server);
    const wrappedFetch: DownloadDeps["fetchNetwork"] = async (url, init) => {
      if (url.includes("/audio/c1.opus")) {
        controller.abort();
        const err = new Error("aborted");
        err.name = "AbortError";
        throw err;
      }
      return server.fetchNetwork(url, init);
    };

    const outcome = await downloadBook(server.doc.id, { ...deps, fetchNetwork: wrappedFetch }, {
      signal: controller.signal,
    });

    expect(outcome.ok).toBe(false);
    expect(outcome.state).toBe("paused");
    // c0 fully cached (came first), c1's opus never landed (aborted before
    // the cache.put), so c1 must be ENTIRELY absent -- never just the json
    // half of the pair.
    const c0 = chunkAudioPaths(server.doc.id, "c0", { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 });
    const c1 = chunkAudioPaths(server.doc.id, "c1", { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 });
    expect(deps.audioCache.store.has(c0.opus)).toBe(true);
    expect(deps.audioCache.store.has(c0.json)).toBe(true);
    expect(deps.audioCache.store.has(c1.opus)).toBe(false);
    expect(deps.audioCache.store.has(c1.json)).toBe(false);

    const manifestRow = deps.manifestStore.rows.get(server.doc.id);
    expect(manifestRow?.downloadState).toBe("paused");
  });

  it("returns a hard 'error' outcome for a document with no engine/voice configured, writing no manifest row", async () => {
    const server = makeFakeServer({ doc: { engine_id: null, voice_id: null } });
    const deps = makeDeps(server);
    const outcome = await downloadBook(server.doc.id, deps);
    expect(outcome.ok).toBe(false);
    expect(outcome.state).toBe("error");
    expect(deps.manifestStore.rows.has(server.doc.id)).toBe(false);
  });

  it("stale handling: a changed chunks.json with audio already downloaded is NOT overwritten, and is reported stale", async () => {
    const serverRun1 = makeFakeServer({
      chunks: [makeChunk("c0", 0, "ch1", "hash-v1-c0"), makeChunk("c1", 1, "ch1", "hash-v1-c1")],
      chapters: [{ id: "ch1", index: 0, title: "Chapter 1", level: 1, start_page: 1, block_ids: [] }],
      readyChunkIds: ["c0"],
      failedChunkIds: ["c1"],
    });
    const deps = makeDeps(serverRun1);
    await downloadBook(serverRun1.doc.id, deps);
    expect(deps.manifestStore.rows.get(serverRun1.doc.id)?.stale).toBe(false);
    const cachedChunksBefore = await deps.bookCache.match(`/api/docs/${serverRun1.doc.id}/chunks`);
    const rawBefore = await cachedChunksBefore!.text();

    // Re-extraction: chunk text (and hash) changed server-side.
    const serverRun2 = makeFakeServer({
      chunks: [makeChunk("c0", 0, "ch1", "hash-v2-c0"), makeChunk("c1", 1, "ch1", "hash-v2-c1")],
      chapters: [{ id: "ch1", index: 0, title: "Chapter 1", level: 1, start_page: 1, block_ids: [] }],
      readyChunkIds: ["c0"],
      failedChunkIds: ["c1"],
    });
    const outcome2 = await downloadBook(serverRun1.doc.id, { ...deps, fetchNetwork: serverRun2.fetchNetwork });
    expect(outcome2.ok).toBe(true);

    const manifestRow = deps.manifestStore.rows.get(serverRun1.doc.id);
    expect(manifestRow?.stale).toBe(true);

    // The cached chunks.json must NOT have been overwritten -- still the
    // v1 content the already-downloaded c0 audio was verified against.
    const cachedChunksAfter = await deps.bookCache.match(`/api/docs/${serverRun1.doc.id}/chunks`);
    const rawAfter = await cachedChunksAfter!.text();
    expect(rawAfter).toBe(rawBefore);

    const coverage = await getBookCoverage(serverRun1.doc.id, deps);
    expect(coverage!.stale).toBe(true);
  });

  it("uses the document's ACTUAL engine/voice, but always downloads speed 1.0 -- client-side stretch (M8) produces every other speed from that one copy", async () => {
    const server = makeFakeServer({
      doc: { engine_id: "chatterbox", voice_id: "some-voice", speed: 1.5 },
      readyChunkIds: ["c0"],
      failedChunkIds: ["c1", "c2", "c3"],
    });
    const deps = makeDeps(server);
    await downloadBook(server.doc.id, deps);

    const { opus } = chunkAudioPaths(server.doc.id, "c0", { engineId: "chatterbox", voiceId: "some-voice", speed: 1.0 });
    expect(deps.audioCache.store.has(opus)).toBe(true);
    expect(server.calls.some((u) => u.includes("e=chatterbox") && u.includes("v=some-voice") && u.includes("s=1.0"))).toBe(
      true,
    );
    // Never requests the document's configured 1.5x -- that speed doesn't
    // exist server-side to download anymore; it's produced client-side.
    expect(server.calls.some((u) => u.includes("s=1.5"))).toBe(false);
  });
});

// ---------------------------------------------------------------------
// Concurrency, throttled bookkeeping, and the retry-gate fix (the "Why
// Nations Fail" bug: strictly serial fetching plus a retry gate that only
// ever ran once for an already-fully-synthesized book).
// ---------------------------------------------------------------------

function makeManyChunks(n: number, chapterId = "chBig"): Chunk[] {
  return Array.from({ length: n }, (_, i) => makeChunk(`m${i}`, i, chapterId));
}

const BIG_CHAPTER: Chapter[] = [{ id: "chBig", index: 0, title: "Big Chapter", level: 1, start_page: 1, block_ids: [] }];

const NO_WAIT = { sleep: async () => {} };

describe("downloadBook -- concurrency, throttled bookkeeping, and the retry-gate fix", () => {
  it("fetches chunks with real overlapping concurrency, capped at the pool size", async () => {
    const chunks = makeManyChunks(24);
    const server = makeFakeServer({ chunks, chapters: BIG_CHAPTER, readyChunkIds: chunks.map((c) => c.id) });
    const deps = makeDeps(server);

    let inFlight = 0;
    let maxInFlight = 0;
    const tracked: DownloadDeps["fetchNetwork"] = async (url, init) => {
      if (!url.includes("/audio/")) return server.fetchNetwork(url, init);
      inFlight++;
      maxInFlight = Math.max(maxInFlight, inFlight);
      await new Promise((resolve) => setTimeout(resolve, 5));
      try {
        return await server.fetchNetwork(url, init);
      } finally {
        inFlight--;
      }
    };

    const outcome = await downloadBook(server.doc.id, { ...deps, fetchNetwork: tracked }, NO_WAIT);

    expect(outcome.ok).toBe(true);
    expect(outcome.chunksDownloaded).toBe(24);
    // Real overlap happened (not accidentally still serial)...
    expect(maxInFlight).toBeGreaterThan(1);
    // ...but bounded at the pool's cap, not unbounded fan-out.
    expect(maxInFlight).toBeLessThanOrEqual(6);
  });

  it("aborts promptly: does not wait for in-flight or queued work to run to completion", async () => {
    const chunks = makeManyChunks(30);
    const server = makeFakeServer({ chunks, chapters: BIG_CHAPTER, readyChunkIds: chunks.map((c) => c.id) });
    const deps = makeDeps(server);
    const controller = new AbortController();

    // Every audio request (json or opus) takes 15ms and honors abort
    // promptly, same as a real in-flight `fetch` would.
    const delayed: DownloadDeps["fetchNetwork"] = (url, init) => {
      if (!url.includes("/audio/")) return server.fetchNetwork(url, init);
      return new Promise<Response>((resolve, reject) => {
        const signal = init?.signal;
        if (signal?.aborted) {
          const err = new Error("aborted");
          err.name = "AbortError";
          reject(err);
          return;
        }
        const timer = setTimeout(() => {
          resolve(server.fetchNetwork(url, init));
        }, 15);
        signal?.addEventListener(
          "abort",
          () => {
            clearTimeout(timer);
            const err = new Error("aborted");
            err.name = "AbortError";
            reject(err);
          },
          { once: true },
        );
      });
    };

    setTimeout(() => controller.abort(), 50);

    // A full, un-aborted run of 30 chunks (2 audio requests each, 6-way
    // concurrency, 15ms/request) would take roughly ceil(30/6) * 2 * 15ms
    // = 150ms. Aborting at 50ms and asserting well under that shows the
    // pool didn't keep grinding through the rest of the queue.
    const started = Date.now();
    const outcome = await downloadBook(server.doc.id, { ...deps, fetchNetwork: delayed }, {
      signal: controller.signal,
      sleep: async () => {},
    });
    const elapsed = Date.now() - started;

    expect(outcome.ok).toBe(false);
    expect(outcome.state).toBe("paused");
    expect(outcome.chunksDownloaded).toBeGreaterThan(0); // some progress landed...
    expect(outcome.chunksDownloaded).toBeLessThan(30); // ...but nowhere near everything.
    expect(elapsed).toBeLessThan(120);
  });

  it("throttles manifest persistence and progress reports, but always ends at the exact final count", async () => {
    const chunks = makeManyChunks(60);
    const server = makeFakeServer({ chunks, chapters: BIG_CHAPTER, readyChunkIds: chunks.map((c) => c.id) });
    const deps = makeDeps(server);

    let putCount = 0;
    const countingManifestStore: ManifestStore = {
      get: (docId) => deps.manifestStore.get(docId),
      put: async (record) => {
        putCount++;
        await deps.manifestStore.put(record);
      },
      delete: (docId) => deps.manifestStore.delete(docId),
    };

    let progressReports = 0;
    const outcome = await downloadBook(
      server.doc.id,
      { ...deps, manifestStore: countingManifestStore },
      { ...NO_WAIT, onProgress: () => { progressReports++; } },
    );

    expect(outcome.ok).toBe(true);
    expect(outcome.chunksDownloaded).toBe(60);

    // Throttled -- nowhere near one write/report per chunk for 60 chunks.
    expect(putCount).toBeLessThan(30);
    expect(progressReports).toBeLessThan(30);

    // But the manifest ends at the exact true count -- the guaranteed
    // final flush never drops the last update, even though most
    // completions never triggered their own flush.
    const row = deps.manifestStore.rows.get(server.doc.id);
    expect(row?.chunkIdsDownloaded.length).toBe(60);
    expect(row?.downloadState).toBe("complete");
    expect(outcome.state).toBe("complete");
  });

  it("retries a chunk that failed verification on the first pass, and still reaches complete -- the 'Why Nations Fail' bug", async () => {
    // A book that is ALREADY 100% synthesized when the download starts
    // (readyChunkIds includes every chunk from the very first poll) --
    // exactly the shape that made `readyNow` never change again after
    // pass 1 under the old code, so the fetch block ran exactly once and
    // a chunk that failed verification on that one pass was NEVER
    // retried. c1's sidecar is served with a WRONG text_hash on its
    // first-ever fetch only, then the correct one after that -- a
    // transient verification failure, not a permanent one.
    const localChunks = [makeChunk("c0", 0, "ch1"), makeChunk("c1", 1, "ch1"), makeChunk("c2", 2, "ch1")];
    const chapters: Chapter[] = [{ id: "ch1", index: 0, title: "Chapter 1", level: 1, start_page: 1, block_ids: [] }];
    const server = makeFakeServer({ chunks: localChunks, chapters, readyChunkIds: ["c0", "c1", "c2"] });
    const deps = makeDeps(server);

    let c1JsonAttempts = 0;
    const flaky: DownloadDeps["fetchNetwork"] = async (url, init) => {
      if (url.includes("/audio/c1.json")) {
        c1JsonAttempts++;
        if (c1JsonAttempts === 1) {
          return fakeResponse(200, {
            json: {
              chunk_id: "c1",
              engine_id: server.doc.engine_id,
              voice_id: server.doc.voice_id,
              speed: server.doc.speed,
              duration_s: 1,
              timing_source: "native",
              words: [],
              text_hash: "WRONG-HASH-FIRST-ATTEMPT-ONLY",
              degraded: false,
            },
          });
        }
      }
      return server.fetchNetwork(url, init);
    };

    const outcome = await downloadBook(server.doc.id, { ...deps, fetchNetwork: flaky }, NO_WAIT);

    // This is the assertion that fails against the pre-fix code: with the
    // old `readyNow !== lastReadyCount` gate, a fully-synthesized book
    // gets exactly one fetch pass, c1 fails verification on it, and the
    // loop then breaks (pending === 0 && synthesizing === 0) having never
    // retried c1 -- stuck at 2/3 forever.
    expect(outcome.ok).toBe(true);
    expect(outcome.state).toBe("complete");
    expect(outcome.chunksDownloaded).toBe(3);
    expect(c1JsonAttempts).toBeGreaterThanOrEqual(2); // proves a retry pass actually happened

    const { opus, json } = chunkAudioPaths(server.doc.id, "c1", { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 });
    expect(deps.audioCache.store.has(opus)).toBe(true);
    expect(deps.audioCache.store.has(json)).toBe(true);
  });

  it("gives up honestly (partial, not stuck-looping) when a chunk permanently fails verification", async () => {
    // c1's sidecar ALWAYS serves the wrong text_hash -- a permanent
    // verification failure, not a transient one. The fix must still
    // terminate (a full pass makes no progress on the remaining chunk)
    // rather than looping forever, and report the true partial count.
    const localChunks = [makeChunk("c0", 0, "ch1"), makeChunk("c1", 1, "ch1")];
    const chapters: Chapter[] = [{ id: "ch1", index: 0, title: "Chapter 1", level: 1, start_page: 1, block_ids: [] }];
    const server = makeFakeServer({
      chunks: localChunks,
      chapters,
      readyChunkIds: ["c0", "c1"],
      sidecarTextHashOverride: { c1: "PERMANENTLY-WRONG-HASH" },
    });
    const deps = makeDeps(server);

    const outcome = await downloadBook(server.doc.id, deps, NO_WAIT);

    expect(outcome.ok).toBe(true); // not a hard error -- a partial download is first-class
    expect(outcome.state).toBe("downloading"); // not "complete" -- honest about the miss
    expect(outcome.chunksDownloaded).toBe(1);
    expect(outcome.chunksTotal).toBe(2);
  });
});

describe("clearBookDownload", () => {
  it("removes the manifest row and every cache entry for the book", async () => {
    const server = makeFakeServer({ readyChunkIds: ["c0", "c1"], failedChunkIds: ["c2", "c3"] });
    const deps = makeDeps(server);
    await downloadBook(server.doc.id, deps);
    expect(deps.audioCache.store.size).toBeGreaterThan(0);
    expect(deps.manifestStore.rows.has(server.doc.id)).toBe(true);

    await clearBookDownload(server.doc.id, deps);

    expect(deps.audioCache.store.size).toBe(0);
    expect(deps.manifestStore.rows.has(server.doc.id)).toBe(false);
    expect(await deps.bookCache.match(`/api/docs/${server.doc.id}/chunks`)).toBeUndefined();
  });
});
