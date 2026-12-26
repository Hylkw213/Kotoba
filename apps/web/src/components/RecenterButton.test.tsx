import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const recenter = vi.hoisted(() => vi.fn());
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => ({ recenter }) }));

import { RecenterButton } from "./RecenterButton";

const text = {
  title: "T",
  page_count: 1,
  chapters: [],
  blocks: [
    { id: "b1", chapter_id: "c1", sentences: [{ id: "s1" }] },
    { id: "b2", chapter_id: "c2", sentences: [{ id: "s2" }] },
  ],
} as never;

describe("RecenterButton", () => {
  let root: Root;
  let wrap: HTMLDivElement;
  let host: HTMLDivElement;
  const rect = (top: number, bottom: number) =>
    ({ top, bottom, left: 0, right: 0, width: 0, height: bottom - top }) as DOMRect;
  const btn = () => host.querySelector<HTMLButtonElement>(".recenter-btn");
  const render = async (chapterId = "c1") => {
    await act(async () => {
      root.render(<RecenterButton text={text} chapterId={chapterId} />);
    });
  };

  beforeEach(() => {
    vi.useFakeTimers();
    recenter.mockClear();
    wrap = document.createElement("div");
    wrap.className = "reader-column-wrap";
    wrap.getBoundingClientRect = () => rect(0, 500);
    const sentence = document.createElement("span");
    sentence.setAttribute("data-sentence-id", "s1");
    sentence.getBoundingClientRect = () => rect(100, 120); // in view
    wrap.appendChild(sentence);
    document.body.appendChild(wrap);
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    useReaderStore.setState({ followingPlayback: true });
    useAudioStore.setState({ currentSentenceId: "s1" });
  });
  afterEach(() => {
    act(() => root.unmount());
    wrap.remove();
    host.remove();
    vi.useRealTimers();
  });

  it("is hidden while following with the sentence in view", async () => {
    await render();
    expect(btn()).toBeNull();
  });

  it("appears after a manual scroll stops following, and has the accessible label", async () => {
    await render();
    await act(async () => {
      useReaderStore.getState().setFollowingPlayback(false);
    });
    expect(btn()?.getAttribute("aria-label")).toBe("Back to current position");
    expect(btn()?.textContent).toContain("Back to current");
  });

  it("appears while browsing a chapter other than the one being played", async () => {
    wrap.querySelector("[data-sentence-id]")!.remove(); // not on screen
    await render("c2");
    expect(btn()).not.toBeNull();
  });

  it("points up when the current sentence is scrolled above the view, down when below", async () => {
    const sentence = wrap.querySelector<HTMLElement>("[data-sentence-id]")!;
    sentence.getBoundingClientRect = () => rect(-200, -180);
    useReaderStore.setState({ followingPlayback: false });
    await render();
    expect(btn()?.dataset.where).toBe("above");
    sentence.getBoundingClientRect = () => rect(700, 720);
    await act(async () => {
      document.dispatchEvent(new Event("scroll"));
    });
    expect(btn()?.dataset.where).toBe("below");
  });

  it("is hidden while following with the sentence in view, whichever chapter is reported", async () => {
    await render("c2");
    expect(btn()).toBeNull();
  });

  it("points toward the playing chapter while browsing another one", async () => {
    wrap.querySelector("[data-sentence-id]")!.remove(); // not on screen
    await render("c2");
    expect(btn()?.dataset.where).toBe("above");
    useAudioStore.setState({ currentSentenceId: "s2" });
    await render("c1");
    expect(btn()?.dataset.where).toBe("below");
  });

  it("is hidden when nothing is playing", async () => {
    useAudioStore.setState({ currentSentenceId: null });
    useReaderStore.setState({ followingPlayback: false });
    await render();
    expect(btn()).toBeNull();
  });

  it("click calls recenter, resumes following and hides the button", async () => {
    useReaderStore.setState({ followingPlayback: false });
    await render();
    await act(async () => {
      btn()!.click();
    });
    expect(recenter).toHaveBeenCalledTimes(1);
    expect(useReaderStore.getState().followingPlayback).toBe(true);
    await act(async () => {
      vi.advanceTimersByTime(300);
    });
    expect(btn()).toBeNull();
  });
});
