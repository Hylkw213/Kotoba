/** `usePlayer()` exposes an imperative API, so its consumers must not
 * re-render when unrelated store slices (position, readiness, engines,
 * chapter, chunk status...) change -- only when `isReady` or `volume` do. */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerProvider, usePlayer, type PlayerApi } from "./PlayerContext";
import { Prefetcher } from "./Prefetcher";
import { MediaElementEngine } from "./MediaElementEngine";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import type { Chunk, Document, DocumentText } from "../api/types";

class FakeEventSource {
  onerror: ((e: unknown) => void) | null = null;
  constructor(public url: string) {}
  addEventListener(): void {}
  removeEventListener(): void {}
  close(): void {}
}

const text: DocumentText = {
  title: "d",
  page_count: 1,
  chapters: [{ id: "ch", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["b1"] }],
  blocks: [
    {
      id: "b1",
      chapter_id: "ch",
      kind: "text",
      page: 0,
      skippable: false,
      text: "One. Two.",
      char_start: 0,
      char_end: 9,
      sentences: [
        { id: "b1:s0", block_id: "b1", char_start: 0, char_end: 4 },
        { id: "b1:s1", block_id: "b1", char_start: 5, char_end: 9 },
      ],
    },
  ],
};
const chunks = [
  {
    id: "c0",
    index: 0,
    chapter_id: "ch",
    block_id: "b1",
    sentence_ids: ["b1:s0", "b1:s1"],
    char_start: 0,
    char_end: 9,
    text: "One. Two.",
    normalized_text: "One. Two.",
    text_hash: "h",
    gap_before_ms: 0,
    is_heading: false,
  },
] as Chunk[];
const doc = {
  id: "d1",
  title: "d",
  filename: "d.epub",
  format: "epub",
  page_count: 1,
  status: "ready",
  error: null,
  created_at: "2026-01-01T00:00:00Z",
  engine_id: "kokoro",
  voice_id: "af_heart",
  speed: 1,
  skip_captions: false,
  skip_footnotes: false,
  skip_tables: false,
  skip_front_matter: true,
  skip_references: true,
  position_sentence_id: null,
  position_offset_s: 0,
  total_words: 2,
  library_book_id: null,
  has_cover: false,
  reading_progress: null,
  background_synthesis: false,
  finished: false,
  deleted_at: null,
} as Document;

describe("PlayerProvider context value", () => {
  const originalFetch = globalThis.fetch;
  const originalES = (globalThis as { EventSource?: unknown }).EventSource;
  let container: HTMLDivElement;
  let root: Root;
  let renders = 0;
  let api: PlayerApi | null = null;

  function Consumer() {
    renders++;
    api = usePlayer();
    return <div>{api.isReady ? "ready" : "not ready"}</div>;
  }

  beforeEach(() => {
    renders = 0;
    api = null;
    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;
    globalThis.fetch = vi.fn(
      async () => new Response(JSON.stringify({ base_speed: 1, durations: [1] }), { status: 200 }),
    ) as unknown as typeof fetch;
    window.localStorage.clear();
    useReaderStore.setState({ currentDocId: "d1", currentDoc: doc, text, chunks, readiness: {}, engines: [] });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root.render(
        <PlayerProvider>
          <Consumer />
        </PlayerProvider>,
      );
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    globalThis.fetch = originalFetch;
    (globalThis as { EventSource?: unknown }).EventSource = originalES;
    useAudioStore.getState().reset();
    useAudioStore.setState({ volume: 1 });
    useReaderStore.setState({ currentDocId: null, currentDoc: null, text: null, chunks: [], engines: [], generation: null });
  });

  it("is ready for an open, ready document", () => {
    expect(api!.isReady).toBe(true);
    expect(container.textContent).toBe("ready");
  });

  it("Retry has the api make the failed parts again, then fetches them", async () => {
    const calls: string[] = [];
    vi.mocked(globalThis.fetch).mockImplementation(async (url) => {
      calls.push(String(url));
      return new Response('{"items":[]}', { status: 200 });
    });
    const fetchAgain = vi.spyOn(Prefetcher.prototype, "retryFailed").mockImplementation(() => void calls.push("fetch"));
    await act(() => api!.retryFailed());
    expect(calls).toEqual(["/api/generation/retry/d1", "fetch"]);
    fetchAgain.mockRestore();
  });

  it("starts over at the saved place when the open book comes back with another text", async () => {
    act(() => useAudioStore.getState().setPosition("c0", "b1:s1", null, 0));
    const again = { ...doc, position_sentence_id: "b1:s0" };
    const answers: [RegExp, unknown][] = [
      [/\/text$/, text],
      [/\/chunks$/, { chunks: [{ ...chunks[0], text_hash: "new" }], readiness: {} }],
      [/\/docs\/d1$/, again],
    ];
    const sent: string[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "PUT") sent.push(url);
      return new Response(JSON.stringify(answers.find(([path]) => path.test(url))?.[1] ?? {}), { status: 200 });
    }) as unknown as typeof fetch;
    await act(async () => useReaderStore.getState().openDocument("d1"));
    expect(useReaderStore.getState().chunks[0].text_hash).toBe("new");
    expect(useAudioStore.getState()).toMatchObject({ docId: "d1", currentSentenceId: "b1:s0" });
    expect(sent.filter((url) => url.includes("position"))).toEqual([]);
  });

  it("goes on playing when the open book comes back with another text", async () => {
    const play = vi.spyOn(MediaElementEngine.prototype, "play").mockImplementation(() => {});
    const arm = vi.spyOn(Prefetcher.prototype, "arm");
    const state = vi.spyOn(MediaElementEngine.prototype, "getState").mockReturnValue("buffering");
    try {
      const again = { "/text": text, "/chunks": { chunks: [{ ...chunks[0], text_hash: "new" }], readiness: {} }, "/docs/d1": doc };
      globalThis.fetch = vi.fn(async (input: RequestInfo | URL) =>
        new Response(JSON.stringify(Object.entries(again).find(([end]) => String(input).endsWith(end))?.[1] ?? {}), { status: 200 }),
      ) as unknown as typeof fetch;
      await act(async () => useReaderStore.getState().openDocument("d1"));
      expect(play).toHaveBeenCalledTimes(1);
      expect(arm).toHaveBeenCalled(); // or nothing is fetched
      state.mockReturnValue("paused");
      await act(async () => useReaderStore.getState().openDocument("d1"));
      expect(play).toHaveBeenCalledTimes(1);
    } finally {
      play.mockRestore();
      arm.mockRestore();
      state.mockRestore();
    }
  });

  it("does not re-render consumers when unrelated store slices change", () => {
    const rendersBefore = renders;
    const apiBefore = api;

    act(() => {
      useAudioStore.getState().setPosition("c0", "b1:s1", 1, 0.5);
      useAudioStore.getState().setPlayhead("c0", 0.75);
      useAudioStore.getState().markChunkStatus("c0", "ready");
      useAudioStore.getState().setChunkDurations([3]);
      useAudioStore.getState().setPlaybackState("paused");
      useReaderStore.setState({
        engines: [
          {
            id: "kokoro",
            display_name: "Kokoro",
            availability: "ready",
            voices: [{ id: "af_heart", name: "Heart" }],
          } as never,
        ],
        readiness: { c0: "ready" },
        currentChapterId: "ch",
      });
    });

    expect(renders).toBe(rendersBefore);
    expect(api).toBe(apiBefore);
  });

  it("keeps method identities across a volume change, and re-renders once for it", () => {
    const rendersBefore = renders;
    const before = api!;

    act(() => {
      api!.setVolume(0.4);
    });

    expect(renders).toBe(rendersBefore + 1);
    expect(api!.volume).toBe(0.4);
    expect(useAudioStore.getState().volume).toBe(0.4);
    expect(window.localStorage.getItem("player.volume")).toBe("0.4");
    expect(api!.play).toBe(before.play);
    expect(api!.seekToSentence).toBe(before.seekToSentence);
    expect(api!.setVolume).toBe(before.setVolume);
  });

  it("clamps volume through the store", () => {
    act(() => {
      api!.setVolume(7);
    });
    expect(api!.volume).toBe(1);
    act(() => {
      api!.setVolume(-1);
    });
    expect(api!.volume).toBe(0);
  });
});
