import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { Chunk, DocumentText } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { browseChapter, recenter, syncChapterForChunk } from "./chapterSync";
import { createPlayerRuntime } from "./playerRuntime";

const text = {
  title: "t",
  page_count: 1,
  chapters: [
    { id: "ch1", index: 0, title: "One", level: 1, start_page: 0, block_ids: ["b1"] },
    { id: "ch2", index: 1, title: "Two", level: 1, start_page: 0, block_ids: ["b2"] },
  ],
  blocks: [
    { id: "b1", chapter_id: "ch1", kind: "text", sentences: [{ id: "s1", block_id: "b1", char_start: 0, char_end: 3 }] },
    { id: "b2", chapter_id: "ch2", kind: "text", sentences: [{ id: "s2", block_id: "b2", char_start: 4, char_end: 7 }] },
  ],
} as unknown as DocumentText;
const chunks = [
  { id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1"] },
  { id: "c2", index: 1, block_id: "b2", sentence_ids: ["s2"] },
] as unknown as Chunk[];

describe("chapterSync", () => {
  beforeEach(() => {
    useReaderStore.setState({ text, chunks, currentChapterId: "ch1", followingPlayback: true });
  });
  afterEach(() => {
    useAudioStore.getState().reset();
    useReaderStore.setState({ text: null, chunks: [], currentChapterId: null });
  });

  it("follows the playing chunk into another chapter", () => {
    const rt = createPlayerRuntime();
    syncChapterForChunk(rt, "c2");
    expect(useReaderStore.getState().currentChapterId).toBe("ch2");
  });

  it("leaves the reader's chapter alone when the voice moves on while the reader reads elsewhere", () => {
    const rt = createPlayerRuntime();
    useReaderStore.setState({ followingPlayback: false });
    syncChapterForChunk(rt, "c2");
    expect(useReaderStore.getState().currentChapterId).toBe("ch1");
  });

  it("an explicit seek into another chapter goes there and follows the voice again", () => {
    const rt = createPlayerRuntime();
    useReaderStore.setState({ followingPlayback: false });
    const nonce = useReaderStore.getState().chapterNavNonce;
    syncChapterForChunk(rt, "c2", true);
    expect(useReaderStore.getState().currentChapterId).toBe("ch2");
    expect(useReaderStore.getState().followingPlayback).toBe(true);
    expect(useReaderStore.getState().chapterNavNonce).toBe(nonce + 1);
  });

  it("the text view reporting the chapter on screen is not a navigation", () => {
    const nonce = useReaderStore.getState().chapterNavNonce;
    useReaderStore.getState().setVisibleChapter("ch2");
    expect(useReaderStore.getState().currentChapterId).toBe("ch2");
    expect(useReaderStore.getState().chapterNavNonce).toBe(nonce);
  });

  it("a chapter-list pick of another chapter stops following; of the voice's chapter follows again", () => {
    const rt = createPlayerRuntime();
    useAudioStore.getState().setPosition("c1", "s1", null, 0);
    browseChapter(rt, "ch2", { follow: true });
    expect(useReaderStore.getState().followingPlayback).toBe(false);
    browseChapter(rt, "ch1", { follow: true });
    expect(useReaderStore.getState().followingPlayback).toBe(true);
  });

  it("does not follow playback while browsing another chapter", () => {
    const rt = createPlayerRuntime();
    useAudioStore.getState().setPosition("c1", "s1", null, 0);
    browseChapter(rt, "ch2");
    expect(rt.browsingChapter).toBe(true);
    expect(useReaderStore.getState().currentChapterId).toBe("ch2");
    useReaderStore.setState({ currentChapterId: "ch2" });
    syncChapterForChunk(rt, "c1");
    expect(useReaderStore.getState().currentChapterId).toBe("ch2");
  });

  it("browsing the playing chapter is not browsing", () => {
    const rt = createPlayerRuntime();
    useAudioStore.getState().setPosition("c1", "s1", null, 0);
    browseChapter(rt, "ch1");
    expect(rt.browsingChapter).toBe(false);
  });

  it("recenter ends browsing, returns to the highlighted sentence's chapter and bumps the nonce", () => {
    const rt = createPlayerRuntime();
    rt.browsingChapter = true;
    useReaderStore.setState({ currentChapterId: "ch2" });
    useAudioStore.getState().setPosition("c1", "s1", null, 0);
    const nonceBefore = useReaderStore.getState().recenterNonce;
    recenter(rt);
    expect(rt.browsingChapter).toBe(false);
    expect(useReaderStore.getState().currentChapterId).toBe("ch1");
    expect(useReaderStore.getState().recenterNonce).not.toBe(nonceBefore);
  });
});
