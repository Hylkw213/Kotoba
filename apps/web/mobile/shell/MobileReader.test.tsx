import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, Document, DocumentText } from "../../src/api/types";
import { MobileReader } from "./MobileReader";

/**
 * This is the test the M7 plan's definition of done calls out by name:
 * "the scroll container is classed `.reader-column-wrap` and playback
 * auto-follow demonstrably works." `TextView.tsx`'s own auto-scroll
 * behavior is already covered exhaustively by `TextView.autoScroll.
 * test.tsx` -- this file doesn't re-litigate that, it proves the ONE
 * thing specific to composing `TextView` inside `MobileReader` instead of
 * `Reader.tsx`: that the element `MobileReader` wraps it in still carries
 * the exact class `TextView.tsx:54`'s `document.querySelector(
 * ".reader-column-wrap")` looks for, so the real (unmocked) `TextView`
 * component's auto-follow effect actually finds its container and fires
 * `scrollIntoView` when the current sentence changes.
 *
 * Every OTHER dependency is mocked -- `useReaderStore`/`useAudioStore`
 * (via a mutable fixture object, the same pattern `TextView.autoScroll.
 * test.tsx` and `SettingsDialog.test.tsx` use), `player/PlayerContext`
 * (a fake `PlayerApi`; `PlayerProvider` becomes a plain passthrough so no
 * real `MediaElementEngine`/`MediaSource` is ever constructed under jsdom) and
 * `api/sse` (no real `EventSource`).
 */

const readerState = vi.hoisted(() => ({
  currentDoc: null as Document | null,
  text: null as DocumentText | null,
  chunks: [] as Chunk[],
  docLoading: false,
  extraction: null as { stage: string; pct: number | null } | null,
  currentChapterId: null as string | null,
  engines: [] as unknown[],
  synthesisProgress: {} as Record<string, unknown>,
  refreshSynthesisProgress: vi.fn(async () => {}),
}));

const audioState = vi.hoisted(() => ({
  currentSentenceId: null as string | null,
  currentWordIndex: null as number | null,
  playbackState: "playing" as const,
  currentChunkId: "chunk-1",
  positionOffsetS: 0,
  chunkDurationsS: null as (number | null)[] | null,
  readiness: {} as Record<string, string>,
  failedReason: {} as Record<string, string | undefined>,
  volume: 1,
  setVolume: vi.fn(),
}));

const fakePlayer = {
  isReady: true,
  play: vi.fn(),
  pause: vi.fn(),
  toggle: vi.fn(),
  seekToSentence: vi.fn(),
  seekRelativeSentence: vi.fn(),
  nextChapter: vi.fn(),
  prevChapter: vi.fn(),
  browseChapter: vi.fn(),
  setSpeed: vi.fn(async () => {}),
  setEngineVoice: vi.fn(async () => {}),
  retryFailed: vi.fn(),
  isBlockSkipped: () => false,
  wordsForChunk: () => undefined,
  timingSourceForChunk: () => undefined,
  volume: 1,
  setVolume: vi.fn(),
};

vi.mock("../../src/store/reader", async (importOriginal) => {
  // Keeps the real `chapterSynthesisStatus`/`chapterSynthesisPercent` --
  // pure helpers `MobileReader` imports from this module -- while
  // replacing only `useReaderStore` itself, same `importOriginal` pattern
  // `SettingsDialog.test.tsx` uses for `api/client`.
  const actual = await importOriginal<typeof import("../../src/store/reader")>();
  return {
    ...actual,
    useReaderStore: (selector: (s: typeof readerState) => unknown) => selector(readerState),
  };
});

vi.mock("../../src/store/audio", () => ({
  useAudioStore: (selector: (s: typeof audioState) => unknown) => selector(audioState),
}));

vi.mock("../../src/player/PlayerContext", () => ({
  PlayerProvider: ({ children }: { children: React.ReactNode }) => children,
  usePlayer: () => fakePlayer,
  usePlayerOptional: () => fakePlayer,
}));

vi.mock("../../src/api/sse", () => ({
  subscribeToEvents: () => ({ close: () => {} }),
  docEventsUrl: (id: string) => `/api/docs/${id}/events`,
}));

function testDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-a",
    title: "Test Book",
    filename: "test.pdf",
    format: "pdf",
    page_count: 1,
    status: "ready",
    error: null,
    created_at: "2026-09-08T12:00:00Z",
    engine_id: "kokoro",
    voice_id: "af_heart",
    speed: 1,
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    position_sentence_id: null,
    position_offset_s: 0,
    total_words: 10,
    library_book_id: null,
    has_cover: false,
    reading_progress: null,
    background_synthesis: false,
    finished: false,
    deleted_at: null,
    ...overrides,
  } as Document;
}

/** Two single-sentence blocks in one chapter -- same shape `TextView.
 * autoScroll.test.tsx`'s own `makeText()` uses, since this test drives
 * the exact same effect inside `TextView`. */
function makeText(): DocumentText {
  return {
    title: "Test Book",
    page_count: 1,
    chapters: [{ id: "c1", index: 0, title: "Chapter 1", level: 1, start_page: 1, block_ids: ["b1", "b2"] }],
    blocks: [
      {
        id: "b1",
        chapter_id: "c1",
        kind: "text",
        page: 1,
        skippable: false,
        text: "First sentence here.",
        char_start: 0,
        char_end: 21,
        sentences: [{ id: "s1", block_id: "b1", char_start: 0, char_end: 21 }],
      },
      {
        id: "b2",
        chapter_id: "c1",
        kind: "text",
        page: 1,
        skippable: false,
        text: "Second sentence here.",
        char_start: 21,
        char_end: 43,
        sentences: [{ id: "s2", block_id: "b2", char_start: 21, char_end: 43 }],
      },
    ],
  };
}

function makeChunk(overrides: Partial<Chunk> = {}): Chunk {
  return {
    id: "chunk-1",
    index: 0,
    chapter_id: "c1",
    block_id: "b1",
    sentence_ids: ["s1", "s2"],
    char_start: 0,
    char_end: 43,
    text: "First sentence here. Second sentence here.",
    normalized_text: "first sentence here. second sentence here.",
    text_hash: "hash",
    gap_before_ms: 0,
    is_heading: false,
    ...overrides,
  };
}

describe("MobileReader", () => {
  let root: Root;
  let container: HTMLDivElement;
  let scrollSpy: ReturnType<typeof vi.fn>;
  let originalScrollIntoView: typeof HTMLElement.prototype.scrollIntoView;

  beforeEach(() => {
    vi.useFakeTimers();
    readerState.currentDoc = testDoc();
    readerState.text = makeText();
    readerState.chunks = [makeChunk()];
    readerState.currentChapterId = null;
    audioState.currentSentenceId = "s1";
    audioState.currentWordIndex = null;

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);

    // jsdom implements no scrollIntoView at all -- stub it directly, same
    // as TextView.autoScroll.test.tsx.
    originalScrollIntoView = HTMLElement.prototype.scrollIntoView;
    scrollSpy = vi.fn();
    HTMLElement.prototype.scrollIntoView = scrollSpy as unknown as typeof HTMLElement.prototype.scrollIntoView;
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    HTMLElement.prototype.scrollIntoView = originalScrollIntoView;
    vi.useRealTimers();
    vi.clearAllMocks();
  });

  it("wraps TextView's scroll container in an element classed .reader-column-wrap", async () => {
    await act(async () => {
      root.render(<MobileReader onClose={vi.fn()} />);
    });
    const wrap = container.querySelector(".reader-column-wrap");
    expect(wrap).not.toBeNull();
    // TextView's own rendered <div className="reader-column"> must be
    // INSIDE it, not just present somewhere else on the page -- otherwise
    // this class could be satisfied vacuously by an unrelated element.
    expect(wrap?.querySelector(".reader-column")).not.toBeNull();
  });

  it("auto-follows playback: the real TextView finds the container and scrolls as the current sentence advances", async () => {
    await act(async () => {
      root.render(<MobileReader onClose={vi.fn()} />);
    });
    // Initial land on chapter open.
    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "auto" }));
    scrollSpy.mockClear();

    // Playback advances to the next sentence.
    audioState.currentSentenceId = "s2";
    await act(async () => {
      root.render(<MobileReader onClose={vi.fn()} />);
    });

    expect(scrollSpy).toHaveBeenCalledWith(expect.objectContaining({ block: "center", behavior: "smooth" }));
  });

  it("never mounts a second reader/player tree alongside it (single PlayerProvider composition)", async () => {
    await act(async () => {
      root.render(<MobileReader onClose={vi.fn()} />);
    });
    // Only one player bar and one text column in the whole tree.
    expect(container.querySelectorAll(".mobile-player").length).toBe(1);
    expect(container.querySelectorAll(".reader-column").length).toBe(1);
  });
});
