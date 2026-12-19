/** Regression: under React StrictMode (dev builds / `just dev-app`) effects
 * are mounted, cleaned up and mounted again. The teardown cleanup destroyed
 * the engine + Prefetcher but left `rt.engine`/`rt.docId` set, so the setup
 * effect's "already built for this doc" guard skipped the rebuild and the
 * player kept a destroyed Prefetcher: Play showed "Buffering" forever and no
 * audio request was ever made. */

import { act, StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerProvider } from "./PlayerContext";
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

const text = {
  title: "d",
  page_count: 1,
  chapters: [{ id: "ch", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["b1"] }],
  blocks: [
    {
      id: "b1", chapter_id: "ch", kind: "text", page: 0, skippable: false, text: "One. Two.", char_start: 0, char_end: 9,
      sentences: [
        { id: "b1:s0", block_id: "b1", char_start: 0, char_end: 4 },
        { id: "b1:s1", block_id: "b1", char_start: 5, char_end: 9 },
      ],
    },
  ],
} as unknown as DocumentText;
const chunks = [
  {
    id: "c0", index: 0, chapter_id: "ch", block_id: "b1", sentence_ids: ["b1:s0", "b1:s1"], char_start: 0, char_end: 9,
    text: "One. Two.", normalized_text: "One. Two.", text_hash: "h", gap_before_ms: 0, is_heading: false,
  },
] as Chunk[];
const doc = {
  id: "d1", title: "d", filename: "d.epub", format: "epub", page_count: 1, status: "ready", error: null,
  created_at: "2026-01-01T00:00:00Z", engine_id: "kokoro", voice_id: "af_heart", speed: 1,
  skip_captions: false, skip_footnotes: false, skip_tables: false, skip_front_matter: true, skip_references: false,
  position_sentence_id: null, position_offset_s: 0, total_words: 2, library_book_id: null, has_cover: false,
  reading_progress: null, background_synthesis: false, finished: false, deleted_at: null,
} as Document;

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("PlayerProvider under StrictMode", () => {
  const originalFetch = globalThis.fetch;
  const originalES = (globalThis as { EventSource?: unknown }).EventSource;
  let container: HTMLDivElement;
  let root: Root;
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;
    fetchMock = vi.fn(async (url: string) =>
      String(url).includes("/audio/durations")
        ? new Response(JSON.stringify({ base_speed: 1, durations: [1] }), { status: 200 })
        : String(url).includes("/audio/")
          ? new Response("", { status: 404 })
          : new Response(JSON.stringify(doc), { status: 200 }),
    );
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    window.localStorage.clear();
    useReaderStore.setState({ currentDocId: "d1", currentDoc: doc, text, chunks, readiness: {}, engines: [] });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    globalThis.fetch = originalFetch;
    (globalThis as { EventSource?: unknown }).EventSource = originalES;
    useAudioStore.getState().reset();
    useReaderStore.setState({ currentDocId: null, currentDoc: null, text: null, chunks: [], engines: [] });
  });

  it("keeps a live Prefetcher that fetches audio once playback becomes active", async () => {
    await act(async () => {
      root.render(
        <StrictMode>
          <PlayerProvider>
            <div />
          </PlayerProvider>
        </StrictMode>,
      );
    });
    fetchMock.mockClear();
    await act(async () => {
      useAudioStore.getState().setPlaybackState("playing");
    });
    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.includes("/audio/c0.webm"))).toBe(true);
  });
});
