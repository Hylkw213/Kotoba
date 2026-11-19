import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerBar } from "./PlayerBar";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";

const player = {
  isReady: true,
  toggle: vi.fn(),
  pause: vi.fn(),
  recenter: vi.fn(),
  setVolume: vi.fn(),
  setSpeed: vi.fn(),
  seekRelativeSentence: vi.fn(),
  seekToSentence: vi.fn(),
  prevChapter: vi.fn(),
  nextChapter: vi.fn(),
  isBlockSkipped: () => false,
  getBufferedChunkIds: () => [] as string[],
};
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));

describe("PlayerBar onOpenReader", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    useReaderStore.setState({
      currentDocId: "d1",
      currentDoc: { id: "d1", title: "My Book", has_cover: false, speed: 1, total_words: 100, status: "ready" } as never,
      text: { chapters: [{ id: "c1", title: "Chapter One" }] } as never,
      currentChapterId: "c1",
      chunks: [{ id: "k1", sentence_ids: ["s1"] }] as never,
      engines: [],
    });
    useAudioStore.setState({ playbackState: "paused", volume: 0.6, positionOffsetS: 0, currentChunkId: null });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("makes the cover/title block a button that calls the handler", () => {
    const onOpen = vi.fn();
    act(() => root.render(<PlayerBar showRecenter={false} onOpenReader={onOpen} />));
    const btn = container.querySelector<HTMLButtonElement>('button[aria-label="Open in reader"]')!;
    expect(btn).not.toBeNull();
    expect(btn.textContent).toContain("Chapter One");
    act(() => btn.click());
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(player.toggle).not.toHaveBeenCalled();
  });

  it("renders no such button without the prop", () => {
    act(() => root.render(<PlayerBar />));
    expect(container.querySelector('button[aria-label="Open in reader"]')).toBeNull();
    expect(container.querySelector("div.player-bar-now")).not.toBeNull();
  });
});
