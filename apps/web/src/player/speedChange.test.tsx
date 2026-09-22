/**
 * M8.3 integration test: a pure speed-only settings change resumes
 * PLAYBACK at the rescaled equivalent position, not a coarse chunk-start
 * restart -- `ensurePrefetcherForSettings` in `PlayerContext.tsx`, backed
 * by `rescaleSeekOffsetS` (`playbackMath.ts`, unit-tested directly in
 * `playbackMath.test.ts`).
 *
 * Mounts a real `PlayerProvider` (same harness style as
 * `positionPersistence.test.tsx`) so the actual effect wiring --
 * `setSpeed` -> `updateSettings` -> the doc-speed effect ->
 * `ensurePrefetcherForSettings` -- is exercised end to end, but isolates
 * the assertion from real Web Audio scheduling/timing by spying on
 * `AudioEngine.prototype`: `currentPosition` is stubbed to a known offset
 * (standing in for "the engine is currently 4s into this chunk"), and
 * `seekToChunk` is spied (NOT replaced -- its real implementation still
 * runs) to capture the exact offset `PlayerContext` computed and passed.
 *
 * This also exercises the real M8.2 stretch pipeline for real: the fake
 * `decodeAudioData` returns a real, spec-shaped `AudioBuffer`-like object
 * (`FakeAudioBuffer`, with real `Float32Array` channel data), and a
 * polyfilled global `AudioBuffer` constructor lets `PlayerContext`'s
 * `stretchAudioBuffer` run the REAL `timeStretch.stretch()` (soundtouchjs)
 * on it when the speed change arms the new Prefetcher -- proving the
 * pipeline doesn't throw end to end, not just in isolation.
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerProvider, usePlayer, type PlayerApi } from "./PlayerContext";
import { AudioEngine } from "./AudioEngine";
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

/** A real-enough `AudioBuffer`-alike: `stretchAudioBuffer`
 * (`PlayerContext.tsx`) reads `numberOfChannels`/`sampleRate`/
 * `getChannelData()` off the decoded buffer and constructs a new instance
 * of the global `AudioBuffer` (polyfilled below) via `copyToChannel`. */
class FakeAudioBuffer {
  numberOfChannels: number;
  length: number;
  sampleRate: number;
  duration: number;
  private channels: Float32Array[];
  constructor(opts: { numberOfChannels: number; length: number; sampleRate: number }) {
    this.numberOfChannels = opts.numberOfChannels;
    this.length = opts.length;
    this.sampleRate = opts.sampleRate;
    this.duration = opts.length / opts.sampleRate;
    this.channels = Array.from({ length: opts.numberOfChannels }, () => new Float32Array(opts.length));
  }
  getChannelData(i: number): Float32Array {
    return this.channels[i];
  }
  copyToChannel(src: Float32Array, i: number): void {
    this.channels[i].set(src);
  }
}

const SAMPLE_RATE = 48000;
const CHUNK_DURATION_S = 1; // short -- keeps the real WSOLA stretch fast

class FakeAudioContext {
  currentTime = 0;
  state = "running" as const;
  destination = {};
  createBufferSource() {
    return { buffer: null, onended: null, connect() {}, start() {}, stop() {} };
  }
  createGain() {
    return { gain: { value: 1 }, connect() {} };
  }
  createMediaStreamDestination() {
    return { stream: { id: "fake" } };
  }
  decodeAudioData() {
    return Promise.resolve(
      new FakeAudioBuffer({ numberOfChannels: 1, length: CHUNK_DURATION_S * SAMPLE_RATE, sampleRate: SAMPLE_RATE }),
    );
  }
  resume() {
    return Promise.resolve();
  }
  close() {
    return Promise.resolve();
  }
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
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    position_sentence_id: null,
    position_offset_s: 0,
    total_words: 2,
    library_book_id: null,
    has_cover: false,
    reading_progress: null,
    background_synthesis: false,
    finished: false,
    deleted_at: null,
  };
  return { doc, text, chunks };
}

describe("M8.3: a pure speed change resumes at the rescaled position, not the chunk start", () => {
  const originalFetch = globalThis.fetch;
  const originalES = (globalThis as { EventSource?: unknown }).EventSource;
  const originalAC = (globalThis as { AudioContext?: unknown }).AudioContext;
  const originalAB = (globalThis as { AudioBuffer?: unknown }).AudioBuffer;
  let container: HTMLDivElement;
  let root: Root;
  let fx: ReturnType<typeof makeFixture>;

  beforeEach(() => {
    fx = makeFixture();
    playerApi = null;

    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;
    (globalThis as { AudioContext?: unknown }).AudioContext = FakeAudioContext;
    (globalThis as { AudioBuffer?: unknown }).AudioBuffer = FakeAudioBuffer;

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
        return new Response(JSON.stringify({ base_speed: 1, durations: fx.chunks.map(() => CHUNK_DURATION_S) }), {
          status: 200,
        });
      }
      const audioMatch = /^\/audio\/([^/]+)\.(opus|json)$/.exec(rest);
      if (audioMatch) {
        const [, chunkId, ext] = audioMatch;
        if (ext === "json") {
          return new Response(
            JSON.stringify({
              chunk_id: chunkId,
              engine_id: fx.doc.engine_id,
              voice_id: fx.doc.voice_id,
              speed: fx.doc.speed,
              duration_s: CHUNK_DURATION_S,
              timing_source: "native",
              words: [],
              text_hash: fx.chunks.find((c) => c.id === chunkId)?.text_hash ?? "",
              degraded: false,
            }),
            { status: 200 },
          );
        }
        return new Response(new Uint8Array([1, 2, 3, 4]), { status: 200 });
      }
      // synthesis trigger/priority/etc -- benign default.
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
    (globalThis as { AudioContext?: unknown }).AudioContext = originalAC;
    (globalThis as { AudioBuffer?: unknown }).AudioBuffer = originalAB;
    useAudioStore.getState().reset();
    useReaderStore.setState({ documents: [], currentDocId: null, currentDoc: null, text: null, chunks: [] });
  });

  it("rescales the resume offset by oldRate/newRate instead of restarting the chunk at 0", async () => {
    await act(async () => {
      await useReaderStore.getState().openDocument(fx.doc.id);
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(playerApi).not.toBeNull();

    // Stand in for "the engine is currently 4s into chunk-0" (at the 1.0x
    // rate the doc opened at) without needing real Web Audio scheduling.
    vi.spyOn(AudioEngine.prototype, "currentPosition").mockReturnValue({ chunkId: "chunk-0", offsetS: 4 });
    const seekSpy = vi.spyOn(AudioEngine.prototype, "seekToChunk");

    await act(async () => {
      await playerApi!.setSpeed(1.5);
    });

    expect(seekSpy).toHaveBeenCalled();
    const call = seekSpy.mock.calls.find((c) => c[0] === "chunk-0");
    expect(call).toBeDefined();
    // 4s at 1.0x is the same point in the original audio as
    // 4 * (1.0 / 1.5) = 2.666...s once re-stretched to 1.5x -- NOT 0
    // (the old chunk-start-restart behavior).
    expect(call![1]).toBeCloseTo(4 * (1 / 1.5), 5);
    expect(call![1]).not.toBe(0);
  });

  it("a genuine engine/voice switch still restarts the chunk at offset 0 (unchanged coarse behavior)", async () => {
    await act(async () => {
      await useReaderStore.getState().openDocument(fx.doc.id);
    });
    await act(async () => {
      await Promise.resolve();
    });
    expect(playerApi).not.toBeNull();

    vi.spyOn(AudioEngine.prototype, "currentPosition").mockReturnValue({ chunkId: "chunk-0", offsetS: 4 });
    const seekSpy = vi.spyOn(AudioEngine.prototype, "seekToChunk");

    await act(async () => {
      await playerApi!.setEngineVoice("kokoro", "af_bella");
    });

    const call = seekSpy.mock.calls.find((c) => c[0] === "chunk-0");
    expect(call).toBeDefined();
    expect(call![1]).toBe(0);
  });
});
