/**
 * M10.3 regression test: a pure speed change sets `MediaElementEngine`'s
 * `playbackRate` directly and does NOT rebuild the Prefetcher or reseek --
 * see `PlayerContext.tsx`'s `ensurePrefetcherForSettings` docstring. Speed
 * no longer touches audio fetching at all (`api.audioUrl` always requests
 * `PLAYBACK_AUDIO_SPEED`, and nothing is stretched client-side since
 * M10.3), so the settings key it's keyed on dropped `s` entirely -- a
 * speed-only change never produces a different key and
 * `ensurePrefetcherForSettings` returns before touching anything.
 *
 * Neither test here ever calls `play()`, so `MediaElementEngine` never
 * lazily creates its `<audio>`/`MediaSource` (that only happens on
 * `appendChunk()`/`play()` -- see that class's docstring) -- no
 * `MediaSource`/`Audio` fakes are needed in this file at all, unlike
 * `positionPersistence.test.tsx`'s one test that does call `play()`.
 *
 * Predecessor: pre-M10.3 this file tested the OLD "rescaled seek-in-place"
 * behavior (`rescaleSeekOffsetS`) via a real WSOLA stretch pipeline, which
 * M10.3 deletes outright -- see the plan. This is a full rewrite, not a
 * port; it's also much smaller, which is the point.
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerProvider, usePlayer, type PlayerApi } from "./PlayerContext";
import { MediaElementEngine } from "./MediaElementEngine";
import { Prefetcher } from "./Prefetcher";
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

let playerApi: PlayerApi | null = null;
function CapturePlayer() {
  playerApi = usePlayer();
  return <div>reader</div>;
}

function Harness() {
  const currentDoc = useReaderStore((s) => s.currentDoc);
  if (!currentDoc) return <div>loading</div>;
  return (
    <PlayerProvider>
      <CapturePlayer />
    </PlayerProvider>
  );
}

function makeFixture(): { doc: Document; text: DocumentText; chunks: Chunk[] } {
  const sentenceIds = [0, 1].map((i) => `b1:s${i}`);
  const text: DocumentText = {
    title: "doc-1",
    page_count: 1,
    chapters: [{ id: "ch-0", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["b1"] }],
    blocks: [
      {
        id: "b1",
        chapter_id: "ch-0",
        kind: "text",
        page: 0,
        skippable: false,
        text: "One. Two.",
        char_start: 0,
        char_end: 9,
        sentences: sentenceIds.map((sid, i) => ({ id: sid, block_id: "b1", char_start: i * 4, char_end: i * 4 + 4 })),
      },
    ],
  };
  const chunks: Chunk[] = sentenceIds.map((sid, i) => ({
    id: `chunk-${i}`,
    index: i,
    chapter_id: "ch-0",
    block_id: "b1",
    sentence_ids: [sid],
    char_start: i * 4,
    char_end: i * 4 + 4,
    text: "One.",
    normalized_text: "One.",
    text_hash: `h${i}`,
    gap_before_ms: 0,
    is_heading: false,
  }));
  const doc: Document = {
    id: "doc-1",
    title: "doc-1",
    filename: "doc-1.epub",
    format: "epub",
    page_count: 1,
    status: "ready",
    error: null,
    created_at: "2026-01-01T00:00:00Z",
    engine_id: "kokoro",
    voice_id: "af_heart",
    speed: 1.0,
    learning: false,
    text_damaged: false, text_growing: false,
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
    cover_version: null,
    reading_progress: null,
    last_active_at: null,
    background_synthesis: false,
    audio_mode: "save",
    finished: false,
    deleted_at: null,
    ephemeral: false,
    bookmark_count: 0,
    readable: true,
    collection_ids: [],
  };
  return { doc, text, chunks };
}

describe("M10.3: a pure speed change sets playbackRate without rebuilding the Prefetcher or reseeking", () => {
  const originalFetch = globalThis.fetch;
  const originalES = (globalThis as { EventSource?: unknown }).EventSource;
  let container: HTMLDivElement;
  let root: Root;
  let fx: ReturnType<typeof makeFixture>;

  beforeEach(() => {
    fx = makeFixture();
    playerApi = null;

    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;

    globalThis.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url).split("?")[0];
      const match = /^\/api\/docs\/([^/]+)(\/.*)?$/.exec(path);
      const rest = match?.[2] ?? "";

      if (rest === "/settings" && init?.method === "PATCH") {
        const update = JSON.parse(String(init.body)) as Partial<Document>;
        Object.assign(fx.doc, update);
        return new Response(JSON.stringify(fx.doc), { status: 200 });
      }
      if (rest === "") return new Response(JSON.stringify(fx.doc), { status: 200 });
      if (rest === "/text") return new Response(JSON.stringify(fx.text), { status: 200 });
      if (rest === "/chunks") {
        const readiness = Object.fromEntries(fx.chunks.map((c) => [c.id, "ready"]));
        return new Response(JSON.stringify({ chunks: fx.chunks, readiness }), { status: 200 });
      }
      if (rest === "/audio/durations") {
        return new Response(JSON.stringify({ base_speed: 1, durations: fx.chunks.map(() => 1) }), { status: 200 });
      }
      // synthesis trigger/priority/etc -- benign default. No audio chunk
      // ever gets fetched in this test (playback never starts -- the
      // Prefetcher stays disarmed), so no `.webm`/`.json` route is needed.
      return new Response("{}", { status: 200 });
    }) as unknown as typeof fetch;

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root.render(<Harness />);
    });
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
    globalThis.fetch = originalFetch;
    (globalThis as { EventSource?: unknown }).EventSource = originalES;
    useAudioStore.getState().reset();
    useReaderStore.setState({ documents: [], currentDocId: null, currentDoc: null, text: null, chunks: [] });
  });

  it("setSpeed sets element.playbackRate and touches neither seekToChunk nor the Prefetcher", async () => {
    await act(async () => {
      await useReaderStore.getState().openDocument(fx.doc.id);
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(playerApi).not.toBeNull();

    const rateSpy = vi.spyOn(MediaElementEngine.prototype, "setPlaybackRate");
    const seekSpy = vi.spyOn(MediaElementEngine.prototype, "seekToChunk");
    const destroySpy = vi.spyOn(Prefetcher.prototype, "destroy");
    const seekCallsBefore = seekSpy.mock.calls.length;
    const destroyCallsBefore = destroySpy.mock.calls.length;

    await act(async () => {
      await playerApi!.setSpeed(1.5);
    });

    expect(rateSpy).toHaveBeenCalledWith(1.5);
    expect(seekSpy.mock.calls.length).toBe(seekCallsBefore); // no reseek
    expect(destroySpy.mock.calls.length).toBe(destroyCallsBefore); // Prefetcher untouched
  });

  it("says so when the speed can't be saved", async () => {
    await act(async () => {
      await useReaderStore.getState().openDocument(fx.doc.id);
    });
    const updateSettings = vi.fn().mockRejectedValue(new Error("gone"));
    const original = useReaderStore.getState().updateSettings;
    useReaderStore.setState({ updateSettings, notice: null });
    await act(async () => {
      await playerApi!.setSpeed(1.5);
    });
    expect(useReaderStore.getState().notice).toBe("Couldn't change the speed. Try again.");
    useReaderStore.setState({ updateSettings: original, notice: null });
  });

  it("a genuine engine/voice switch reloads the chunk, to continue at the spoken sentence", async () => {
    await act(async () => {
      await useReaderStore.getState().openDocument(fx.doc.id);
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(playerApi).not.toBeNull();

    vi.spyOn(MediaElementEngine.prototype, "currentPosition").mockReturnValue({ chunkId: "chunk-0", offsetS: 4 });
    const seekSpy = vi.spyOn(MediaElementEngine.prototype, "seekToChunk");

    await act(async () => {
      await playerApi!.setEngineVoice("kokoro", "af_bella");
    });

    const call = seekSpy.mock.calls.find((c) => c[0] === "chunk-0");
    expect(call).toBeDefined();
    expect(call![2]).toMatchObject({ force: true, resolveOffsetS: expect.any(Function) });
  });
});
