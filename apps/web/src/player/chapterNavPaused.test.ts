import { beforeEach, describe, expect, it, vi } from "vitest";
import { decodedChunks, useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import type { Chunk, Document, DocumentText } from "../api/types";
import { createPlayerRuntime } from "./playerRuntime";
import { chapterNav, play, seekRelativeSentence } from "./playerActions";

const sent = (id: string, block: string) => ({ id, block_id: block, char_start: 0, char_end: 4 });
const text = {
  title: "d",
  page_count: 1,
  chapters: [
    { id: "ch1", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["b1"] },
    { id: "ch2", index: 1, title: "Two", level: 1, start_page: 0, block_ids: ["b2"] },
  ],
  blocks: [
    { id: "b1", chapter_id: "ch1", kind: "text", page: 0, skippable: false, text: "", char_start: 0, char_end: 4, sentences: [sent("s1", "b1")] },
    { id: "b2", chapter_id: "ch2", kind: "text", page: 0, skippable: false, text: "", char_start: 4, char_end: 8, sentences: [sent("s2", "b2")] },
  ],
} as unknown as DocumentText;
const mk = (id: string, index: number, ch: string, block: string, sid: string, cs: number): Chunk =>
  ({ id, index, chapter_id: ch, block_id: block, sentence_ids: [sid], char_start: cs, char_end: cs + 4,
    text: "abcd", normalized_text: "abcd", text_hash: id, gap_before_ms: 0, is_heading: false }) as Chunk;
const chunks = [mk("c0", 0, "ch1", "b1", "s1", 0), mk("c1", 1, "ch2", "b2", "s2", 4)];
const doc = { id: "d1", status: "ready", speed: 1, skip_captions: false, skip_footnotes: false,
  skip_tables: false, skip_front_matter: false, skip_references: false } as unknown as Document;

function setup(state: string) {
  useReaderStore.setState({ currentDocId: "d1", currentDoc: doc, chunks, text, readiness: {}, engines: [], settings: null } as never);
  useAudioStore.setState({ playbackState: state, currentChunkId: "c0" } as never);
  decodedChunks.clear();
  const engine = { getState: () => state, currentPosition: () => ({ chunkId: "c0", offsetS: 1 }),
    seekToChunk: vi.fn(), getBufferedChunkIds: () => [], play: vi.fn(), pause: vi.fn() };
  const rt = createPlayerRuntime();
  rt.engine = engine as never;
  return { rt, engine };
}

describe("chapterNav while paused", () => {
  beforeEach(() => decodedChunks.clear());

  it("moves the spot but does not start playback", () => {
    const { rt, engine } = setup("paused");
    chapterNav(rt, 1);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c1", 0);
    expect(engine.play).not.toHaveBeenCalled();
  });

  it("keeps playing (no extra play()) while playing", () => {
    const { rt, engine } = setup("playing");
    chapterNav(rt, 1);
    expect(engine.seekToChunk).toHaveBeenCalledWith("c1", 0);
    expect(engine.play).not.toHaveBeenCalled();
  });
});

describe("over what can't or shouldn't be played", () => {
  const more = {
    ...text,
    chapters: [text.chapters[0], { ...text.chapters[1], id: "pic", index: 1, block_ids: ["p"] }, { ...text.chapters[1], index: 2 }],
    blocks: [
      text.blocks[0],
      { ...text.blocks[1], id: "p", chapter_id: "pic", kind: "image", sentences: [] },
      { ...text.blocks[1], id: "f", kind: "footnote", skippable: true, sentences: [sent("sf", "f")] },
      text.blocks[1],
    ],
  } as unknown as DocumentText;
  const parts = [chunks[0], mk("cf", 1, "ch2", "f", "sf", 4), { ...chunks[1], index: 2 }];
  const open = (skip_footnotes: boolean) => {
    const it = setup("playing");
    useReaderStore.setState({ text: more, chunks: parts, currentDoc: { ...doc, skip_footnotes } } as never);
    useAudioStore.setState({ currentSentenceId: "s1" } as never);
    return it;
  };

  it("the next chapter passes one without text, and starts after skipped notes", () => {
    const { rt, engine } = open(true);
    chapterNav(rt, 1);
    expect(engine.seekToChunk.mock.calls[0][0]).toBe("c1");
  });

  it("the next chapter starts at the notes when they are read", () => {
    const { rt, engine } = open(false);
    chapterNav(rt, 1);
    expect(engine.seekToChunk.mock.calls[0][0]).toBe("cf");
  });

  it("the next sentence isn't a skipped one", () => {
    const { rt, engine } = open(true);
    seekRelativeSentence(rt, 1);
    expect(engine.seekToChunk.mock.calls[0][0]).toBe("c1");
  });

  it("Play at the end of the book starts it again", async () => {
    const { rt, engine } = setup("ended");
    useReaderStore.setState({ currentDoc: { ...doc, engine_id: "kokoro", voice_id: "af_heart" } } as never);
    await play(rt);
    expect(engine.seekToChunk.mock.calls[0].slice(0, 2)).toEqual(["c0", 0]);
    expect(engine.play).toHaveBeenCalled();
  });
});
