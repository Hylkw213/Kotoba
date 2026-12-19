/** Integration: with a fake <audio>/MediaSource, pressing Play and letting
 * the element's clock cross into the second chunk must move the store's
 * current sentence/chunk (i.e. the Highlighter is alive and wired to the
 * live engine), both with and without StrictMode's mount/unmount/mount. */

import { act, StrictMode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerProvider, usePlayer, type PlayerApi } from "./PlayerContext";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import type { Chunk, Document, DocumentText } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

class FakeEventSource {
  onerror: ((e: unknown) => void) | null = null;
  constructor(public url: string) {}
  addEventListener(): void {}
  removeEventListener(): void {}
  close(): void {}
}

class Target {
  private l = new Map<string, Set<() => void>>();
  addEventListener(t: string, cb: () => void, o?: { once?: boolean }) {
    const f = o?.once ? () => { this.removeEventListener(t, f); cb(); } : cb;
    if (!this.l.has(t)) this.l.set(t, new Set());
    this.l.get(t)!.add(f);
  }
  removeEventListener(t: string, cb: () => void) { this.l.get(t)?.delete(cb); }
  fire(t: string) { for (const cb of [...(this.l.get(t) ?? [])]) cb(); }
}
const elements: FakeAudio[] = [];
class FakeAudio extends Target {
  currentTime = 0; volume = 1; playbackRate = 1; src = ""; paused = true; error = null;
  constructor() { super(); elements.push(this); }
  play() { this.paused = false; return Promise.resolve(); }
  pause() { this.paused = true; }
}
class FakeSB extends Target {
  mode = ""; updating = false; end = 0; has = false;
  get buffered() {
    const end = this.end;
    return this.has ? { length: 1, start: () => 0, end: () => end } : { length: 0, start: () => 0, end: () => 0 };
  }
  appendBuffer() {
    this.updating = true;
    queueMicrotask(() => { this.has = true; this.end += 2; this.updating = false; this.fire("updateend"); });
  }
  remove() {}
  abort() {}
}
class FakeMS extends Target {
  readyState = "open";
  addSourceBuffer() { return new FakeSB(); }
  endOfStream() {}
}

const mk = (id: string, index: number, s0: string, s1: string, cs: number): Chunk =>
  ({
    id, index, chapter_id: "ch", block_id: "b1", sentence_ids: [s0, s1], char_start: cs, char_end: cs + 20,
    text: "x", normalized_text: "x", text_hash: id, gap_before_ms: 0, is_heading: false,
  }) as Chunk;
const chunks = [mk("c0", 0, "b1:s0", "b1:s1", 0), mk("c1", 1, "b1:s2", "b1:s3", 20), mk("c2", 2, "b1:s4", "b1:s5", 40)];
const text = {
  title: "d", page_count: 1,
  chapters: [{ id: "ch", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["b1"] }],
  blocks: [{
    id: "b1", chapter_id: "ch", kind: "text", page: 0, skippable: false, text: "x".repeat(60), char_start: 0, char_end: 60,
    sentences: [0, 1, 2, 3, 4, 5].map((i) => ({ id: `b1:s${i}`, block_id: "b1", char_start: i * 10, char_end: i * 10 + 10 })),
  }],
} as unknown as DocumentText;
const doc = {
  id: "d1", title: "d", filename: "d.epub", format: "epub", page_count: 1, status: "ready", error: null,
  created_at: "2026-01-01T00:00:00Z", engine_id: "kokoro", voice_id: "af_heart", speed: 1,
  skip_captions: false, skip_footnotes: false, skip_tables: false, skip_front_matter: false, skip_references: false,
  position_sentence_id: "b1:s2", position_offset_s: 0, total_words: 2, library_book_id: null, has_cover: false,
  reading_progress: null, background_synthesis: false, finished: false, deleted_at: null,
} as Document;

describe.each([
  [false, false],
  [true, false],
  // The doc is re-opened while the reader is mounted (StrictMode runs App's
  // open-document effect twice), so `text` is replaced by an equal-content
  // object after the engine was built: the engine-setup effect re-runs and
  // must neither rebuild nor leave the Highlighter stopped.
  [false, true],
  [true, true],
])("highlight follows playback (StrictMode=%s, text replaced=%s)", (strict, replaceText) => {
  const originalFetch = globalThis.fetch;
  const originalES = (globalThis as { EventSource?: unknown }).EventSource;
  let container: HTMLDivElement;
  let root: Root;
  let api: PlayerApi | null = null;

  function Consumer() {
    api = usePlayer();
    return null;
  }

  beforeEach(() => {
    elements.length = 0;
    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;
    (window as unknown as { Audio: unknown }).Audio = FakeAudio;
    (window as unknown as { MediaSource: unknown }).MediaSource = FakeMS;
    URL.createObjectURL = () => "blob:fake";
    URL.revokeObjectURL = () => {};
    globalThis.fetch = vi.fn(async (url: string) => {
      const u = String(url);
      if (u.includes(".webm")) return new Response(new ArrayBuffer(8), { status: 200 });
      if (u.includes(".json")) {
        return new Response(JSON.stringify({ words: [{ w: "x", s: 0, e: 1, char_start: 0, char_end: 5 }, { w: "y", s: 1, e: 2, char_start: 10, char_end: 15 }], duration_s: 2, timing_source: "native" }), { status: 200 });
      }
      if (u.includes("/audio/durations")) return new Response(JSON.stringify({ base_speed: 1, durations: [2, 2, 2] }), { status: 200 });
      return new Response(JSON.stringify(doc), { status: 200 });
    }) as unknown as typeof fetch;
    window.localStorage.clear();
    // Auto-rewind off: this test plays from a saved spot and asserts exact positions.
    useReaderStore.setState({ currentDocId: "d1", currentDoc: doc, text, chunks, readiness: {}, engines: [], settings: { auto_rewind: false } as never });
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

  it("moves currentSentenceId/currentChunkId after the clock crosses into chunk 2", async () => {
    const tree = (
      <PlayerProvider>
        <Consumer />
      </PlayerProvider>
    );
    await act(async () => root.render(strict ? <StrictMode>{tree}</StrictMode> : tree));
    if (replaceText) {
      await act(async () => useReaderStore.setState({ text: { ...text }, chunks: [...chunks] }));
    }
    expect(useAudioStore.getState().currentSentenceId).toBe("b1:s2");
    await act(async () => api!.play());
    const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 700)); });
    await settle();
    expect(useAudioStore.getState().playbackState).toBe("playing");
    const el = elements[elements.length - 1];
    el.currentTime = 2.5; // into chunk c2 (c1 starts at 0, each is 2s)
    await settle();
    expect(useAudioStore.getState().currentChunkId).toBe("c2");
    expect(["b1:s4", "b1:s5"]).toContain(useAudioStore.getState().currentSentenceId);
  });
});
