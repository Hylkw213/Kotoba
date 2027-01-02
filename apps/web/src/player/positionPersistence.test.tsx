/** Regression harness for "the reader saved my position in the wrong
 * place", at the only layer that can actually reproduce it: a mounted
 * `PlayerProvider` driven through real document switches.
 *
 * The bug this exists for: `persistPositionNow` measured the position in
 * the document the engine was built for, but wrote it through the store's
 * `currentDocId`. It runs from an effect cleanup and from unmount -- both
 * of which React fires *after* `openDocument` has already pointed the
 * store at the next document -- so opening book B stamped book A's
 * sentence id onto B, silently destroying B's real reading position.
 * Sentence ids are per-document (`b814:s0` is a real, unrelated sentence
 * in most books), so nothing downstream rejected it.
 *
 * None of that is visible from the store alone -- it's a property of
 * React's commit ordering -- hence the full mount. `Harness` reproduces
 * `Reader.tsx`'s `if (!currentDoc) return <.../>` early return verbatim,
 * because that early return is what unmounts `PlayerProvider` mid-switch
 * and runs the save that did the damage.
 *
 * The environment fakes below are deliberately thin: the player never
 * plays here (opening a document only *primes* it), so no audio is ever
 * fetched or decoded -- see the `armed:` note in `PlayerContext`'s
 * Prefetcher setup.
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerProvider, usePlayer, type PlayerApi } from "./PlayerContext";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import type { Chunk, Document, DocumentText } from "../api/types";

// --- fixtures: two documents with DISJOINT sentence-id namespaces, so a
// position written to the wrong document is detectable by inspection. (In
// the wild the ids collided -- that is exactly why nothing caught it.) ---

interface Fixture {
  doc: Document;
  text: DocumentText;
  chunks: Chunk[];
}

function makeFixture(id: string, prefix: string, savedSentence: string | null): Fixture {
  const sentenceIds = [0, 1, 2].map((i) => `${prefix}b1:s${i}`);
  const text: DocumentText = {
    title: id,
    page_count: 1,
    chapters: [{ id: `${prefix}ch-0`, index: 0, title: "One", level: 1, start_page: 0, block_ids: [`${prefix}b1`] }],
    blocks: [
      {
        id: `${prefix}b1`,
        chapter_id: `${prefix}ch-0`,
        kind: "text",
        page: 0,
        skippable: false,
        text: "One. Two. Three.",
        char_start: 0,
        char_end: 16,
        sentences: sentenceIds.map((sid, i) => ({
          id: sid,
          block_id: `${prefix}b1`,
          char_start: i * 5,
          char_end: i * 5 + 5,
        })),
      },
    ],
  };
  const chunks: Chunk[] = sentenceIds.map((sid, i) => ({
    id: `${prefix}chunk-${i}`,
    index: i,
    chapter_id: `${prefix}ch-0`,
    block_id: `${prefix}b1`,
    sentence_ids: [sid],
    char_start: i * 5,
    char_end: i * 5 + 5,
    text: "One.",
    normalized_text: "One.",
    text_hash: `${prefix}${i}`,
    gap_before_ms: 0,
    is_heading: false,
  }));
  const doc: Document = {
    id,
    title: id,
    filename: `${id}.epub`,
    format: "epub",
    page_count: 1,
    status: "ready",
    error: null,
    created_at: "2026-01-01T00:00:00Z",
    engine_id: "kokoro",
    voice_id: "af_heart",
    speed: 1,
    learning: false,
    text_damaged: false, text_growing: false,
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    skip_references: true,
    position_sentence_id: savedSentence,
    position_offset_s: 0,
    total_words: 3,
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

/** Every `PUT /api/docs/{id}/position` the mounted player made. */
interface PositionWrite {
  docId: string;
  sentenceId: string | null;
}

class FakeEventSource {
  onerror: ((e: unknown) => void) | null = null;
  constructor(public url: string) {}
  addEventListener(): void {}
  removeEventListener(): void {}
  close(): void {}
}

/** Minimal `MediaSource`/`SourceBuffer`/`<audio>` fakes -- needed only by
 * "saves the sentence you clicked" below, the one test in this file that
 * calls `seekToSentence` (which calls `engine.play()` when the player
 * wasn't already active). Every other test here only opens/primes/switches
 * documents, which never touches `MediaElementEngine`'s element/MediaSource
 * at all (`_ensureReady()` is lazy, triggered only by `appendChunk()`/
 * `play()` -- see that class's docstring), so this file needs no
 * `AudioContext`/decode fakes anymore at all (M10.3 dropped Web Audio
 * scheduling entirely). Same spirit as `MediaElementEngine.test.ts`'s own
 * fakes, trimmed to the bare minimum this integration test exercises. */
class FakeSourceBuffer {
  mode = "segments";
  updating = false;
  addEventListener(): void {}
  removeEventListener(): void {}
}
class FakeMediaSource {
  readyState: "open" = "open";
  addEventListener(): void {}
  removeEventListener(): void {}
  addSourceBuffer(): FakeSourceBuffer {
    return new FakeSourceBuffer();
  }
  endOfStream(): void {}
}
class FakeAudioElement {
  currentTime = 0;
  volume = 1;
  playbackRate = 1;
  src = "";
  addEventListener(): void {}
  removeEventListener(): void {}
  play(): Promise<void> {
    return Promise.resolve();
  }
  pause(): void {}
}

/** Hands the live `usePlayer()` API out to the test, the way `TextView`
 * gets it for click-to-seek. */
let playerApi: PlayerApi | null = null;

function CapturePlayer() {
  playerApi = usePlayer();
  return <div>reader</div>;
}

function Harness() {
  // Mirrors `Reader.tsx`: no open document -> no PlayerProvider. This
  // early return is what makes a document switch an UNMOUNT of the
  // provider, which is where the corrupting save came from.
  const currentDoc = useReaderStore((s) => s.currentDoc);
  if (!currentDoc) return <div>loading</div>;
  return (
    <PlayerProvider>
      <CapturePlayer />
    </PlayerProvider>
  );
}

describe("position persistence across document switches", () => {
  const originalFetch = globalThis.fetch;
  const originalES = (globalThis as { EventSource?: unknown }).EventSource;
  const originalMS = (globalThis as { MediaSource?: unknown }).MediaSource;
  const originalAudio = (globalThis as { Audio?: unknown }).Audio;
  let container: HTMLDivElement;
  let root: Root;
  let writes: PositionWrite[];
  let fixtures: Record<string, Fixture>;
  let createObjectURLSpy: ReturnType<typeof vi.spyOn>;
  let revokeObjectURLSpy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    writes = [];
    fixtures = {
      // Two books, each with its own saved position -- the real setup: you
      // are partway into both and move between them.
      "doc-a": makeFixture("doc-a", "a-", "a-b1:s1"),
      "doc-b": makeFixture("doc-b", "b-", "b-b1:s2"),
    };

    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;
    (globalThis as { MediaSource?: unknown }).MediaSource = FakeMediaSource;
    (globalThis as { Audio?: unknown }).Audio = FakeAudioElement;
    createObjectURLSpy = vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:fake");
    revokeObjectURLSpy = vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    globalThis.fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url).split("?")[0];
      const match = /^\/api\/docs\/([^/]+)(\/.*)?$/.exec(path);
      const docId = match?.[1] ?? "";
      const rest = match?.[2] ?? "";
      const fx = fixtures[docId];

      if (rest === "/position" && init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as { position_sentence_id: string | null };
        writes.push({ docId, sentenceId: body.position_sentence_id });
        return new Response(JSON.stringify(fx?.doc ?? {}), { status: 200 });
      }
      if (rest === "" && fx) return new Response(JSON.stringify(fx.doc), { status: 200 });
      if (rest === "/text" && fx) return new Response(JSON.stringify(fx.text), { status: 200 });
      if (rest === "/chunks" && fx) {
        return new Response(JSON.stringify({ chunks: fx.chunks, readiness: {} }), { status: 200 });
      }
      if (rest === "/audio/durations") {
        return new Response(JSON.stringify({ base_speed: 1, durations: [1, 1, 1] }), { status: 200 });
      }
      // synthesis pause/resume and anything else the provider pokes at.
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
    globalThis.fetch = originalFetch;
    (globalThis as { EventSource?: unknown }).EventSource = originalES;
    (globalThis as { MediaSource?: unknown }).MediaSource = originalMS;
    (globalThis as { Audio?: unknown }).Audio = originalAudio;
    createObjectURLSpy.mockRestore();
    revokeObjectURLSpy.mockRestore();
    useAudioStore.getState().reset();
    useReaderStore.setState({ documents: [], currentDocId: null, currentDoc: null, text: null, chunks: [] });
  });

  /** Opens `id` and lets every effect (and the awaits inside
   * `openDocument`) settle, the way a click in the library does. */
  async function open(id: string): Promise<void> {
    await act(async () => {
      await useReaderStore.getState().openDocument(id);
    });
    await act(async () => {
      await Promise.resolve();
    });
  }

  it("never writes one document's sentence id onto another, over 100 switches", async () => {
    // 100 switches back and forth. Each `open()` unmounts the provider for
    // the document being left and mounts one for the document being
    // opened, i.e. runs the exact cleanup that used to corrupt the row.
    for (let i = 0; i < 100; i++) {
      await open(i % 2 === 0 ? "doc-a" : "doc-b");
      act(() => playerApi!.seekToSentence(i % 2 === 0 ? "a-b1:s2" : "b-b1:s1"));
    }

    expect(writes.length).toBeGreaterThan(0);
    const leaked = writes.filter(
      (w) => w.sentenceId !== null && !w.sentenceId.startsWith(w.docId === "doc-a" ? "a-" : "b-"),
    );
    expect(leaked).toEqual([]);
  });

  it("writes nothing for books that were only opened, over 100 switches", async () => {
    for (let i = 0; i < 100; i++) {
      await open(i % 2 === 0 ? "doc-a" : "doc-b");
    }

    // A save would make this computer the last one read on, and the phone
    // would drop what was read on it meanwhile.
    expect(writes).toEqual([]);
  });

  it("saves the sentence you clicked, not the one you left", async () => {
    // Click-to-seek on a chunk whose audio isn't synthesized yet: the
    // Highlighter can never name the new sentence (nothing to decode), so
    // before the fix the store still held the sentence the player was
    // PRIMED at, and leaving the reader saved that stale one -- you came
    // back to where you were before the click.
    await open("doc-a");
    expect(playerApi).not.toBeNull();
    act(() => {
      playerApi!.seekToSentence("a-b1:s2");
    });
    await open("doc-b");

    const forA = writes.filter((w) => w.docId === "doc-a");
    expect(forA.length).toBeGreaterThan(0);
    expect(forA[forA.length - 1].sentenceId).toBe("a-b1:s2");
  });

  it("names a place in the rest of a split sentence the same as the book closes", async () => {
    const a = fixtures["doc-a"];
    const [c0, c1, c2] = a.chunks;
    a.chunks = [
      { ...c0, sentence_ids: ["a-b1:s0"] },
      { ...c1, sentence_ids: ["a-b1:s0", "a-b1:s1"] },
      { ...c2, sentence_ids: ["a-b1:s2"] },
    ];
    await open("doc-a");
    act(() => {
      playerApi!.seekToSentence("a-b1:s1"); // the second part...
      useAudioStore.setState({ currentSentenceId: "a-b1:s0" }); // ...where s0 is still being read
    });
    await open("doc-b");
    expect(writes.filter((w) => w.docId === "doc-a").at(-1)?.sentenceId).toBe("a-b1:s1");
  });

  it("survives switches fired faster than they settle", async () => {
    // Clicking through the library quicker than each open resolves: the
    // store's `currentDocId` moves several times while one provider is
    // still mounted, which is the interleaving a save keyed off
    // "whatever is open now" is least able to survive.
    for (let i = 0; i < 50; i++) {
      await act(async () => {
        const first = useReaderStore.getState().openDocument("doc-a");
        const second = useReaderStore.getState().openDocument("doc-b");
        await Promise.all([first, second]);
      });
    }
    await act(async () => {
      await Promise.resolve();
    });

    const leaked = writes.filter(
      (w) => w.sentenceId !== null && !w.sentenceId.startsWith(w.docId === "doc-a" ? "a-" : "b-"),
    );
    expect(leaked).toEqual([]);
  });
});
