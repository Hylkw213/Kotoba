import { beforeEach, describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  chunks: [] as unknown[],
  decoded: new Map<string, { words: unknown[] }>(),
  setPosition: vi.fn(),
}));

vi.mock("../store/reader", () => ({ useReaderStore: { getState: () => ({}) } }));
vi.mock("../store/audio", () => ({
  decodedChunks: { get: (id: string) => h.decoded.get(id) },
  useAudioStore: { getState: () => ({ setPosition: h.setPosition, setPositionOffset: vi.fn(), currentChunkId: null, settingsKey: { e: "kokoro", v: "af", s: "1.0" } }) },
}));
vi.mock("./chapterBrowsing", () => ({ nextBrowsingState: () => null, nextChapterIdForNav: () => null }));
vi.mock("./chapterSync", () => ({ syncChapterForChunk: vi.fn(), playingChunkChapterId: vi.fn() }));
vi.mock("./hooks/usePrefetch", () => ({ ensurePrefetcherForSettings: vi.fn() }));
vi.mock("./hooks/usePositionPersistence", () => ({ persistPositionNow: vi.fn() }));
vi.mock("./playerRuntime", () => ({
  getChunks: () => h.chunks,
  getDoc: () => ({ id: "doc1" }),
  getText: vi.fn(),
  getSentenceMap: () => new Map([["s1", { char_start: 0, char_end: 40 }], ["s2", { char_start: 20, char_end: 40 }]]),
  isActivePlaybackState: (s: string) => s === "playing",
  isChunkSkipped: vi.fn(),
  nothingReadFrom: () => false,
}));

import { afterEach } from "vitest";
import { seekToSentence } from "./playerActions";

const chunk = (id: string, index: number, cs: number, ce: number, text: string) => ({
  id, index, char_start: cs, char_end: ce, text, sentence_ids: ["s1"], block_id: "b", chapter_id: "c",
});

describe("seekToSentence word clicks", () => {
  beforeEach(() => {
    h.chunks = [chunk("k1", 0, 0, 20, "One two three four; "), chunk("k2", 1, 20, 40, "five six seven eight.")];
    h.decoded.clear();
  });
  const rt = () => ({ engine: { getState: () => "playing", seekToChunk: vi.fn(), play: vi.fn(), getBufferedChunkIds: (): string[] => [] }, prefetcher: null }) as never;

  it("keepPaused: a seek while paused moves the spot but does not start playback", () => {
    const r = { engine: { getState: () => "paused", seekToChunk: vi.fn(), play: vi.fn(), getBufferedChunkIds: (): string[] => [] }, prefetcher: null };
    seekToSentence(r as never, "s1", undefined, { keepPaused: true });
    expect(r.engine.seekToChunk).toHaveBeenCalled();
    expect(r.engine.play).not.toHaveBeenCalled();
    seekToSentence(r as never, "s1"); // a plain click still starts playback
    expect(r.engine.play).toHaveBeenCalledTimes(1);
  });

  it("seeks within the second chunk of a multi-chunk sentence", () => {
    h.decoded.set("k2", {
      words: [
        { w: "five", s: 0, e: 0.3, char_start: 0, char_end: 4 },
        { w: "six", s: 0.5, e: 0.8, char_start: 5, char_end: 8 },
      ],
    });
    const r = rt() as { engine: { seekToChunk: ReturnType<typeof vi.fn> } };
    seekToSentence(r as never, "s1", 26); // "six" is global 25..28
    expect(r.engine.seekToChunk).toHaveBeenCalledWith("k2", 0.5);
  });

  it("a sentence whose audio isn't loaded starts where it does once that is there", () => {
    h.chunks = [{ ...chunk("k1", 0, 0, 40, "One two three four; five six seven eight."), sentence_ids: ["s0", "s2"] }];
    const r = rt() as { engine: { seekToChunk: ReturnType<typeof vi.fn> } };
    seekToSentence(r as never, "s2");
    const { resolveOffsetS } = r.engine.seekToChunk.mock.calls[0][2];
    h.decoded.set("k1", { words: [{ w: "One", s: 0, e: 0.3, char_start: 0, char_end: 3 }, { w: "five", s: 2.5, e: 2.8, char_start: 20, char_end: 24 }] });
    expect(resolveOffsetS()).toBe(2.5);
  });

  const flush = () => new Promise((r) => setTimeout(r, 0));
  afterEach(() => vi.unstubAllGlobals());

  it("undecoded chunk: fetches timings, then issues exactly ONE seek to the word", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true,
      json: async () => ({ words: [{ w: "six", s: 0.7, e: 1, char_start: 5, char_end: 8 }] }),
    })));
    const r = rt() as { engine: { seekToChunk: ReturnType<typeof vi.fn> } };
    seekToSentence(r as never, "s1", 26);
    expect(r.engine.seekToChunk).not.toHaveBeenCalled();
    await flush();
    expect(r.engine.seekToChunk).toHaveBeenCalledTimes(1);
    expect(r.engine.seekToChunk).toHaveBeenCalledWith("k2", 0.7);
    await new Promise((x) => setTimeout(x, 400));
    expect(r.engine.seekToChunk).toHaveBeenCalledTimes(1);
  });

  it("a sentence whose audio is loaded without its word times gets those first", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({
      ok: true,
      json: async () => ({ words: [{ w: "One", s: 0, e: 0.3, char_start: 0, char_end: 3 }, { w: "five", s: 2.5, e: 2.8, char_start: 20, char_end: 24 }] }),
    })));
    h.chunks = [{ ...chunk("k1", 0, 0, 40, "One two three four; five six seven eight."), sentence_ids: ["s0", "s2"] }];
    const r = { engine: { getState: () => "playing", seekToChunk: vi.fn(), play: vi.fn(), getBufferedChunkIds: () => ["k1"] }, prefetcher: null };
    seekToSentence(r as never, "s2");
    await flush();
    expect(r.engine.seekToChunk.mock.calls).toEqual([["k1", 2.5]]);
  });

  it("a word whose audio isn't made yet starts at the word once it is", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false })));
    const r = rt() as { engine: { seekToChunk: ReturnType<typeof vi.fn> } };
    seekToSentence(r as never, "s1", 26);
    await flush();
    const { resolveOffsetS } = r.engine.seekToChunk.mock.calls[0][2];
    h.decoded.set("k2", { words: [{ w: "five", s: 0, e: 0.3, char_start: 0, char_end: 4 }, { w: "six", s: 0.5, e: 0.8, char_start: 5, char_end: 8 }] });
    expect(resolveOffsetS()).toBe(0.5);
  });

  it("failed fetch: one seek to the clicked chunk's start", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false })));
    const r = rt() as { engine: { seekToChunk: ReturnType<typeof vi.fn> } };
    seekToSentence(r as never, "s1", 26);
    await flush();
    expect(r.engine.seekToChunk).toHaveBeenCalledTimes(1);
    expect(r.engine.seekToChunk).toHaveBeenCalledWith("k2", 0, { resolveOffsetS: expect.any(Function) });
  });

  it("latest click wins over an in-flight fetch", async () => {
    let release!: () => void;
    const gate = new Promise<void>((res) => (release = res));
    vi.stubGlobal("fetch", vi.fn(async () => {
      await gate;
      return { ok: true, json: async () => ({ words: [{ w: "six", s: 0.7, e: 1, char_start: 5, char_end: 8 }] }) };
    }));
    const r = rt() as { engine: { seekToChunk: ReturnType<typeof vi.fn> } };
    seekToSentence(r as never, "s1", 26);
    seekToSentence(r as never, "s1"); // plain sentence click supersedes
    release();
    await flush();
    expect(r.engine.seekToChunk).toHaveBeenCalledTimes(1);
    expect(r.engine.seekToChunk).toHaveBeenCalledWith("k1", 0);
  });
});
