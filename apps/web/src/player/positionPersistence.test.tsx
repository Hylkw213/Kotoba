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
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    position_sentence_id: savedSentence,
    position_offset_s: 0,
    total_words: 3,
    library_book_id: null,
    has_cover: false,
    reading_progress: null,
    background_synthesis: false,
    finished: false,
    deleted_at: null,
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
    return Promise.resolve({ duration: 1 } as unknown as AudioBuffer);
  }
  resume() {
    return Promise.resolve();
  }
  close() {
    return Promise.resolve();
  }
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
  const originalAC = (globalThis as { AudioContext?: unknown }).AudioContext;
  let container: HTMLDivElement;
  let root: Root;
  let writes: PositionWrite[];
  let fixtures: Record<string, Fixture>;

  beforeEach(() => {
    writes = [];
    fixtures = {
      // Two books, each with its own saved position -- the real setup: you
      // are partway into both and move between them.
      "doc-a": makeFixture("doc-a", "a-", "a-b1:s1"),
      "doc-b": makeFixture("doc-b", "b-", "b-b1:s2"),
    };

    (globalThis as { EventSource?: unknown }).EventSource = FakeEventSource;
    (globalThis as { AudioContext?: unknown }).AudioContext = FakeAudioContext;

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
    (globalThis as { AudioContext?: unknown }).AudioContext = originalAC;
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
    }

    expect(writes.length).toBeGreaterThan(0);
    const leaked = writes.filter(
      (w) => w.sentenceId !== null && !w.sentenceId.startsWith(w.docId === "doc-a" ? "a-" : "b-"),
    );
    expect(leaked).toEqual([]);
  });

  it("keeps each document's own saved position intact across 100 switches", async () => {
    for (let i = 0; i < 100; i++) {
      await open(i % 2 === 0 ? "doc-a" : "doc-b");
    }

    // Whatever was written for a document must be the position that
    // document was primed at -- not a neighbour's, and not the start of
    // the book.
    for (const w of writes) {
      expect(w.sentenceId).toBe(fixtures[w.docId].doc.position_sentence_id);
    }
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
