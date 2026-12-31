import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, DocPositionEvent, DocumentText } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { resetOwnPositionWrite, useReaderStore } from "../../store/reader";
import { createPlayerRuntime, type PlayerRuntime } from "../playerRuntime";
import { applyRemotePosition, currentSpot, forgetMoveOnPlay, persistPositionNow, resyncPositionFromServer, saveAtEnd, saveWhenCaughtUp, settleAt, watchTouches } from "./usePositionPersistence";

const chunks = [
  { id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1"] },
  { id: "c2", index: 1, block_id: "b1", sentence_ids: ["s2"] },
] as unknown as Chunk[];

describe("persistPositionNow", () => {
  let rt: PlayerRuntime;
  let save: ReturnType<typeof vi.fn>;
  let original: unknown;

  beforeEach(() => {
    rt = createPlayerRuntime();
    rt.engine = { currentPosition: () => ({ chunkId: "c1", offsetS: 2.5 }) } as never;
    save = vi.fn();
    original = useReaderStore.getState().updateDocumentPositionById;
    useReaderStore.setState({
      chunks,
      currentDoc: { id: "d1" } as never,
      updateDocumentPositionById: save as never,
    });
    useAudioStore.setState({ docId: "d1", currentSentenceId: "s1" });
  });
  afterEach(() => {
    useReaderStore.setState({
      chunks: [],
      currentDoc: null,
      updateDocumentPositionById: original as never,
    });
    useAudioStore.getState().reset();
  });

  it("saves the sentence and engine offset when sentence and engine agree on the chunk", () => {
    persistPositionNow(rt);
    expect(save).toHaveBeenCalledWith("d1", { position_sentence_id: "s1", position_offset_s: 2.5, at_ms: expect.any(Number) }, undefined);
  });

  it("saves offset 0 when the sentence is in a different chunk than the engine", () => {
    useAudioStore.setState({ currentSentenceId: "s2" });
    persistPositionNow(rt);
    expect(save).toHaveBeenCalledWith("d1", { position_sentence_id: "s2", position_offset_s: 0, at_ms: expect.any(Number) }, undefined);
  });

  it("addresses the write by the given doc id and forwards keepalive", () => {
    persistPositionNow(rt, "d1", { keepalive: true });
    expect(save).toHaveBeenCalledWith("d1", expect.anything(), { keepalive: true });
  });

  it("saves nothing when the audio store belongs to another document", () => {
    persistPositionNow(rt, "other");
    useAudioStore.setState({ docId: "d2" });
    persistPositionNow(rt);
    expect(save).not.toHaveBeenCalled();
  });

  it("saves nothing while still at the place the book was opened at, but does after a move", () => {
    settleAt(rt, "d1", { chunkId: "c1", offsetS: 2.5 });
    persistPositionNow(rt);
    expect(save).not.toHaveBeenCalled();
    rt.moves += 1; // the user picked a place, even one in the same spot of the audio
    persistPositionNow(rt);
    expect(save).toHaveBeenCalledTimes(1);
    persistPositionNow(rt); // and once saved it is not saved again
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("saves again when the save before failed", async () => {
    save.mockImplementationOnce(() => ({ then: (_: unknown, no: (e: Error) => void) => no(new Error("api away")) }));
    const seen = vi.fn();
    process.once("unhandledRejection", seen);
    persistPositionNow(rt);
    await new Promise((r) => setTimeout(r, 0));
    expect(rt.settled).toBeNull();
    persistPositionNow(rt);
    expect(save).toHaveBeenCalledTimes(2);
  });

  it("says how long ago a place was picked that is only saved now", () => {
    settleAt(rt, "d1", { chunkId: "c1", offsetS: 0 });
    rt.moves += 1;
    rt.movedAt = Date.now() - 3_600_000; // paused, the next chapter an hour ago
    persistPositionNow(rt);
    expect(save.mock.calls[0]![1].age_s).toBeCloseTo(3600, 0);
    rt.movedAt = Date.now() - 60_000;
    const stop = forgetMoveOnPlay(rt);
    useAudioStore.setState({ playbackState: "playing" }); // a click on a sentence plays it
    stop();
    rt.settled = null;
    persistPositionNow(rt);
    expect(save.mock.calls[1]![1]).not.toHaveProperty("age_s");
  });

  it("sends the place again when the page goes away before the api answered", async () => {
    let answer!: () => void;
    save.mockReturnValueOnce(new Promise<void>((r) => (answer = r)));
    persistPositionNow(rt);
    persistPositionNow(rt); // no need
    persistPositionNow(rt, "d1", { keepalive: true });
    expect(save).toHaveBeenCalledTimes(2);
    answer();
    await new Promise((r) => setTimeout(r, 0));
    persistPositionNow(rt, "d1", { keepalive: true }); // answered
    expect(save).toHaveBeenCalledTimes(2);
  });

  it("saves again when the highlight catches up with the voice", () => {
    rt.engine = { currentPosition: () => ({ chunkId: "c2", offsetS: 0.2 }) } as never;
    useAudioStore.setState({ playbackState: "paused" });
    const stop = saveWhenCaughtUp(rt, "d1");
    persistPositionNow(rt);
    useAudioStore.setState({ currentSentenceId: "s2" }); // at once
    stop();
    persistPositionNow(rt);
    expect(save.mock.calls.map((c) => c[1].position_sentence_id)).toEqual(["s1", "s2"]);
    expect(save.mock.calls[1]![1].at_ms).toBe(save.mock.calls[0]![1].at_ms); // not older than the first
  });

  it("saves again when the highlight catches up within the same part, as at the end of a book", () => {
    useReaderStore.setState({ chunks: [{ id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1", "s2"] }] as unknown as Chunk[] });
    useAudioStore.setState({ playbackState: "ended" });
    const stop = saveWhenCaughtUp(rt, "d1");
    persistPositionNow(rt);
    useAudioStore.setState({ currentSentenceId: "s2" });
    stop();
    persistPositionNow(rt);
    expect(save.mock.calls.map((c) => c[1].position_sentence_id)).toEqual(["s1", "s2"]);
  });

  it("keeps the sentence picked while its audio wasn't there yet, whatever the highlight says after", () => {
    useReaderStore.setState({ chunks: [{ id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1", "s2"] }] as unknown as Chunk[] });
    useAudioStore.setState({ currentSentenceId: "s2", playbackState: "paused" });
    const stop = saveWhenCaughtUp(rt, "d1");
    persistPositionNow(rt);
    useAudioStore.setState({ currentSentenceId: "s1" }); // the audio came in, the engine still at its start
    stop();
    persistPositionNow(rt); // the book closes
    expect(save.mock.calls.map((c) => c[1].position_sentence_id)).toEqual(["s2"]);
  });

  it("keeps the age of a late save that is sent again as the window closes", () => {
    save.mockReturnValue(new Promise(() => {})); // under way
    rt.unsaved = { docId: "d1", chunkId: "c1", offsetS: 2.5, moves: rt.moves, at: Date.now() - 3_600_000 };
    persistPositionNow(rt);
    persistPositionNow(rt, "d1", { keepalive: true });
    expect(save).toHaveBeenCalledTimes(2);
    expect(save.mock.calls[1]![1].age_s).toBeGreaterThan(3599);
    expect(save.mock.calls[1]![1].at_ms).toBe(save.mock.calls[0]![1].at_ms);
  });

  it("names a place in the rest of a split sentence by one that begins there", () => {
    useReaderStore.setState({
      chunks: [
        { id: "c0", index: 0, block_id: "b1", sentence_ids: ["s0", "s1"] },
        { id: "c1", index: 1, block_id: "b1", sentence_ids: ["s1", "s2"] },
        { id: "c2", index: 2, block_id: "b1", sentence_ids: ["s3"] },
      ] as unknown as Chunk[],
    });
    expect(currentSpot(rt, "d1", { anchored: false })?.sentenceId).toBe("s1"); // what a bookmark goes on
    persistPositionNow(rt); // the engine is in c1, reading the rest of s1
    expect(save).toHaveBeenCalledWith("d1", { position_sentence_id: "s2", position_offset_s: 2.5, at_ms: expect.any(Number) }, undefined);
  });

  it("does not name a place by the book's last sentence before that is read", () => {
    // The api takes the last sentence for the end of the book.
    useReaderStore.setState({
      chunks: [
        { id: "c0", index: 0, block_id: "b1", sentence_ids: ["s0", "s1"] },
        { id: "c1", index: 1, block_id: "b1", sentence_ids: ["s1", "s2"] },
      ] as unknown as Chunk[],
    });
    persistPositionNow(rt);
    expect(save).toHaveBeenCalledWith("d1", { position_sentence_id: "s1", position_offset_s: 0, at_ms: expect.any(Number) }, undefined);
  });

  it("saves nothing without an engine, position or sentence", () => {
    useAudioStore.setState({ currentSentenceId: null });
    persistPositionNow(rt);
    rt.engine = null;
    useAudioStore.setState({ currentSentenceId: "s1" });
    persistPositionNow(rt);
    expect(save).not.toHaveBeenCalled();
  });
});

describe("applyRemotePosition", () => {
  const chunks2 = [
    { id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1", "s1b"], char_start: 0 },
    { id: "c2", index: 1, block_id: "b1", sentence_ids: ["s2"], char_start: 100 },
  ] as unknown as Chunk[];
  const text = {
    blocks: [
      {
        id: "b1",
        sentences: [
          { id: "s1", char_start: 0, char_end: 40 },
          { id: "s1b", char_start: 40, char_end: 90 },
          { id: "s2", char_start: 100, char_end: 150 },
        ],
      },
    ],
  } as unknown as DocumentText;
  let rt: PlayerRuntime;
  let seek: ReturnType<typeof vi.fn>;
  /** An event as it comes in: through the store, which keeps back the echoes. */
  const receive = (e: DocPositionEvent) => {
    useReaderStore.getState().onDocPosition(e);
    if (useReaderStore.getState().lastDocPositionEvent === e) applyRemotePosition(rt, e);
  };
  const evt = (over: Partial<DocPositionEvent> = {}): DocPositionEvent => ({
    doc_id: "d1",
    position_sentence_id: "s2",
    position_offset_s: 4.2,
    reading_progress: 0.5,
    finished: false,
    last_active_at: null,
    ...over,
  });

  beforeEach(() => {
    rt = createPlayerRuntime();
    seek = vi.fn();
    rt.engine = {
      currentPosition: () => ({ chunkId: "c1", offsetS: 1 }),
      seekToChunk: seek,
    } as never;
    resetOwnPositionWrite();
    useReaderStore.setState({ chunks: chunks2, text, currentDoc: { id: "d1" } as never, currentDocId: "d1" });
    useAudioStore.setState({ docId: "d1", currentSentenceId: "s1", playbackState: "paused" });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    useReaderStore.setState({ chunks: [], text: null, currentDoc: null, currentDocId: null });
    useAudioStore.getState().reset();
  });

  it("re-primes a paused open doc at the event's chunk and in-chunk offset, and seeds the store", () => {
    applyRemotePosition(rt, evt());
    expect(seek).toHaveBeenCalledWith("c2", 4.2);
    const a = useAudioStore.getState();
    expect(a.currentChunkId).toBe("c2");
    expect(a.currentSentenceId).toBe("s2");
    expect(rt.settled).toMatchObject({ docId: "d1", chunkId: "c2", offsetS: 4.2 });
  });

  it("shows the new place also after scrolling away here, unless that was just now", () => {
    const stop = watchTouches();
    vi.useFakeTimers({ toFake: ["Date"] });
    useReaderStore.setState({ followingPlayback: false });
    rt.browsingChapter = true; // scrolled into another chapter in the Pages view
    window.dispatchEvent(new Event("wheel"));
    applyRemotePosition(rt, evt());
    expect(useReaderStore.getState().followingPlayback).toBe(false);
    expect(rt.browsingChapter).toBe(true);
    vi.setSystemTime(Date.now() + 31_000);
    applyRemotePosition(rt, evt({ position_offset_s: 6 }));
    expect(useReaderStore.getState().followingPlayback).toBe(true);
    expect(rt.browsingChapter).toBe(false); // the chapter list goes along
    vi.useRealTimers();
    stop();
  });

  it("ignores the event while actively playing", () => {
    useAudioStore.setState({ playbackState: "playing" });
    applyRemotePosition(rt, evt());
    expect(seek).not.toHaveBeenCalled();
  });

  it("ignores an event for another document", () => {
    applyRemotePosition(rt, evt({ doc_id: "other" }));
    expect(seek).not.toHaveBeenCalled();
  });

  it("ignores events while the chunks aren't loaded", () => {
    useReaderStore.setState({ chunks: [] });
    applyRemotePosition(rt, evt());
    expect(seek).not.toHaveBeenCalled();
  });

  it("ignores the echo of this client's own save", async () => {
    const original = useReaderStore.getState().updateDocumentPositionById;
    useReaderStore.setState({ updateDocumentPositionById: vi.fn() as never });
    // Real implementation records the write; call it with the API stubbed.
    const api = await import("../../api/client");
    vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
    useReaderStore.setState({ updateDocumentPositionById: original });
    await useReaderStore
      .getState()
      .updateDocumentPositionById("d1", { position_sentence_id: "s2", position_offset_s: 0 });
    receive(evt({ position_offset_s: 0 }));
    expect(seek).not.toHaveBeenCalled();
  });

  it("skips a position the engine is already at (within 0.5 s)", () => {
    applyRemotePosition(rt, evt({ position_sentence_id: "s1", position_offset_s: 1.2 }));
    expect(seek).not.toHaveBeenCalled();
  });

  it("falls back to the sentence's start when the offset is 0", () => {
    vi.spyOn(decodedChunks, "get").mockReturnValue({
      words: [
        { w: "a", s: 0, e: 1, char_start: 0, char_end: 5 },
        { w: "b", s: 3.3, e: 4, char_start: 45, char_end: 50 },
      ],
    } as never);
    applyRemotePosition(rt, evt({ position_sentence_id: "s1b", position_offset_s: 0 }));
    expect(seek).toHaveBeenCalledWith("c1", 3.3);
  });

  it("ignores the echoes of several quick saves, whatever order they are known in", async () => {
    const api = await import("../../api/client");
    vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
    const save = (sid: string, at: number) =>
      useReaderStore.getState().updateDocumentPositionById("d1", { position_sentence_id: sid, position_offset_s: at });
    await Promise.all([save("s2", 1), save("s1", 9)]);
    receive(evt({ position_offset_s: 1 })); // the first one's
    receive(evt({ position_sentence_id: "s1", position_offset_s: 9 }));
    expect(seek).not.toHaveBeenCalled();
  });

  it("follows the phone back to a place this client saved before", async () => {
    const api = await import("../../api/client");
    vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
    await useReaderStore.getState().updateDocumentPositionById("d1", { position_sentence_id: "s2", position_offset_s: 3 });
    receive(evt({ position_offset_s: 3 })); // the echo
    expect(seek).not.toHaveBeenCalled();
    receive(evt({ position_offset_s: 3 })); // the phone's
    expect(seek).toHaveBeenCalledWith("c2", 3);
  });

  it("ignores a place from before its own save, whose echo is still to come", async () => {
    const api = await import("../../api/client");
    vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
    await useReaderStore.getState().updateDocumentPositionById("d1", { position_sentence_id: "s1", position_offset_s: 1 });
    receive(evt()); // the phone's, saved just before ours
    expect(seek).not.toHaveBeenCalled();
    receive(evt({ position_sentence_id: "s1", position_offset_s: 1 })); // our echo
    receive(evt()); // the phone's, after ours
    expect(seek).toHaveBeenCalledWith("c2", 4.2);
  });

  describe("resyncPositionFromServer", () => {
    const old = { id: "d1", position_sentence_id: "s2", position_offset_s: 4 } as never;

    it("saves a move the api never got instead of taking it back", async () => {
      const api = await import("../../api/client");
      const get = vi.spyOn(api, "getDocument").mockResolvedValue(old);
      const put = vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
      rt.settled = null; // its save failed
      await resyncPositionFromServer(rt);
      expect(get).not.toHaveBeenCalled();
      expect(seek).not.toHaveBeenCalled();
      expect(put).toHaveBeenCalledWith("d1", { position_sentence_id: "s1", position_offset_s: 1, at_ms: expect.any(Number) }, undefined);
    });

    it("says how old a late save is, and goes to the api's place when that is newer", async () => {
      const api = await import("../../api/client");
      vi.spyOn(api, "getDocument").mockResolvedValue(old);
      const put = vi.spyOn(api, "updateDocumentPosition").mockRejectedValueOnce(new Error("away")).mockResolvedValue(old);
      process.once("unhandledRejection", () => {});
      persistPositionNow(rt, "d1");
      expect(put.mock.calls[0][1]).not.toHaveProperty("age_s");
      await new Promise((r) => setTimeout(r, 30));
      await resyncPositionFromServer(rt);
      await new Promise((r) => setTimeout(r, 0));
      expect(put.mock.calls[1][1].age_s).toBeGreaterThan(0.02);
      expect(seek).toHaveBeenCalledWith("c2", 4); // the phone's, picked after ours
    });

    it("isn't taken back by an answer from before its own save or the phone's place", async () => {
      const api = await import("../../api/client");
      const get = vi.spyOn(api, "getDocument").mockResolvedValue(old);
      let answer!: () => void;
      vi.spyOn(api, "updateDocumentPosition").mockImplementation((id, u) => new Promise((r) => (answer = () => r({ id, ...u } as never))));
      persistPositionNow(rt, "d1");
      await resyncPositionFromServer(rt); // the save is under way
      expect(get).not.toHaveBeenCalled();
      answer();
      await new Promise((r) => setTimeout(r, 0));
      const asking = resyncPositionFromServer(rt);
      settleAt(rt, "d1", { chunkId: "c1", offsetS: 1 }); // the phone's came meanwhile
      await asking;
      expect(get).toHaveBeenCalled();
      expect(seek).not.toHaveBeenCalled();
    });

    it("stays where it is after a late save that the api took", async () => {
      const api = await import("../../api/client");
      const get = vi.spyOn(api, "getDocument").mockResolvedValue(old);
      const put = vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
      rt.moves += 1;
      rt.movedAt = Date.now() - 60_000;
      await resyncPositionFromServer(rt);
      await new Promise((r) => setTimeout(r, 0));
      expect(put.mock.calls[0]![1].age_s).toBeGreaterThan(59);
      expect(get).not.toHaveBeenCalled();
      expect(seek).not.toHaveBeenCalled();
    });

    it("leaves a place picked while it was asking", async () => {
      const api = await import("../../api/client");
      vi.spyOn(api, "getDocument").mockImplementation(async () => {
        rt.moves += 1;
        return old;
      });
      settleAt(rt, "d1", { chunkId: "c1", offsetS: 1 });
      await resyncPositionFromServer(rt);
      expect(seek).not.toHaveBeenCalled();
    });

    it("stays in the middle of a very long sentence, saved by its start", async () => {
      const api = await import("../../api/client");
      const long = [
        { id: "c1", index: 0, block_id: "b1", sentence_ids: ["s1"], char_start: 0 },
        { id: "c2", index: 1, block_id: "b1", sentence_ids: ["s1"], char_start: 20 },
        { id: "c3", index: 2, block_id: "b1", sentence_ids: ["s1", "s2"], char_start: 30 },
      ] as unknown as Chunk[];
      useReaderStore.setState({ chunks: long });
      rt.engine = { currentPosition: () => ({ chunkId: "c2", offsetS: 1 }), seekToChunk: seek } as never;
      const put = vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
      persistPositionNow(rt, "d1");
      await new Promise((r) => setTimeout(r, 0));
      expect(put.mock.calls[0]![1]).toMatchObject({ position_sentence_id: "s1", position_offset_s: 0 });
      vi.spyOn(api, "getDocument").mockResolvedValue({ id: "d1", position_sentence_id: "s1", position_offset_s: 0 } as never);
      await resyncPositionFromServer(rt);
      expect(seek).not.toHaveBeenCalled();
    });

    it("goes to the api's place otherwise", async () => {
      const api = await import("../../api/client");
      vi.spyOn(api, "getDocument").mockResolvedValue(old);
      settleAt(rt, "d1", { chunkId: "c1", offsetS: 1 });
      await resyncPositionFromServer(rt);
      expect(seek).toHaveBeenCalledWith("c2", 4);
    });
  });

  it("saves the end of the book when it is reached", async () => {
    const api = await import("../../api/client");
    const put = vi.spyOn(api, "updateDocumentPosition").mockImplementation(async (id, u) => ({ id, ...u }) as never);
    useAudioStore.setState({ playbackState: "playing" });
    const stop = saveAtEnd(rt, "d1");
    useAudioStore.setState({ playbackState: "ended" });
    expect(put).toHaveBeenCalledTimes(1);
    stop();
  });
});
