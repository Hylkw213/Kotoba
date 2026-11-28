import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Chunk, Document } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { createPlayerRuntime, type PlayerRuntime } from "../player/playerRuntime";
import { useConnectStore } from "./connectStore";
import { useDesktopReporter } from "./useDesktopReporter";

const client = vi.hoisted(() => ({
  postPhoneCommand: vi.fn(),
  putDesktopNowPlaying: vi.fn(),
  deleteDesktopNowPlaying: vi.fn(),
}));
vi.mock("../api/client", async (orig) => ({ ...(await orig<typeof import("../api/client")>()), ...client }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const chunks = [{ id: "c1", index: 0, block_id: "b1", sentence_ids: ["s0"] }] as unknown as Chunk[];
const doc = { id: "d1", title: "Moby", status: "ready", speed: 1, total_words: 100 } as unknown as Document;

function Harness({ rt }: { rt: PlayerRuntime }) {
  useDesktopReporter(rt);
  return null;
}

describe("useDesktopReporter", () => {
  let root: Root;
  let container: HTMLDivElement;
  let rt: PlayerRuntime;

  beforeEach(() => {
    vi.useFakeTimers();
    Object.values(client).forEach((f) => f.mockReset().mockResolvedValue(undefined));
    rt = createPlayerRuntime();
    rt.docId = "d1";
    rt.engine = { currentPosition: () => ({ chunkId: "c1", offsetS: 1 }) } as never;
    useConnectStore.setState({ phone: null });
    useReaderStore.setState({ currentDocId: null, currentDoc: null, chunks: [], text: null });
    container = document.createElement("div");
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    vi.useRealTimers();
    useReaderStore.setState({ currentDocId: null, currentDoc: null, chunks: [], text: null });
    useAudioStore.getState().reset();
  });

  function load(playbackState: "playing" | "paused") {
    act(() => {
      useReaderStore.setState({ currentDocId: "d1", currentDoc: doc, chunks, text: { chapters: [], blocks: [] } as never });
      useAudioStore.setState({ docId: "d1", playbackState, currentChunkId: "c1", currentSentenceId: "s0", positionOffsetS: 1, chunkDurationsS: [30] });
    });
  }

  it("reports on load, on pause, heartbeats while playing, and DELETEs when the book closes", async () => {
    act(() => root.render(<Harness rt={rt} />));
    expect(client.putDesktopNowPlaying).not.toHaveBeenCalled();

    load("paused");
    await act(async () => void vi.advanceTimersByTime(200));
    expect(client.putDesktopNowPlaying).toHaveBeenCalledTimes(1);
    expect(client.putDesktopNowPlaying.mock.calls[0][0]).toMatchObject({ doc_id: "d1", playing: false, sentence_id: "s0", offset_s: 1, position_ms: 1000 });

    act(() => useAudioStore.setState({ playbackState: "playing" }));
    await act(async () => void vi.advanceTimersByTime(200));
    expect(client.putDesktopNowPlaying).toHaveBeenCalledTimes(2);
    expect(client.putDesktopNowPlaying.mock.calls[1][0].playing).toBe(true);

    // Steady playback: nothing until the 10 s heartbeat.
    const play = async (seconds: number) => {
      for (let i = 0; i < seconds * 2; i++) {
        useAudioStore.setState({ positionOffsetS: useAudioStore.getState().positionOffsetS + 0.5 });
        await act(async () => void vi.advanceTimersByTime(500));
      }
    };
    await play(5);
    expect(client.putDesktopNowPlaying).toHaveBeenCalledTimes(2);
    await play(6);
    expect(client.putDesktopNowPlaying).toHaveBeenCalledTimes(3);

    act(() => useReaderStore.getState().closeDocument());
    await act(async () => void vi.advanceTimersByTime(600));
    expect(client.deleteDesktopNowPlaying).toHaveBeenCalledTimes(1);
  });

  it("one player at a time: starting to play pauses a playing phone", async () => {
    useConnectStore.getState().setPhone({
      doc_id: "d1", export_id: null, title: "x", chapter_title: null, playing: true, position_ms: 0,
      duration_ms: 1, speed: 1, sentence_id: null, updated_at: "", device_name: "Pixel",
    });
    act(() => root.render(<Harness rt={rt} />));
    load("paused");
    await act(async () => void vi.advanceTimersByTime(200));
    expect(client.postPhoneCommand).not.toHaveBeenCalled();
    act(() => useAudioStore.setState({ playbackState: "playing" }));
    await act(async () => void vi.advanceTimersByTime(200));
    expect(client.postPhoneCommand).toHaveBeenCalledWith({ action: "pause" });
  });
});
