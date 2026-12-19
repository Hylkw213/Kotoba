import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DocumentText, SentencePositions } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { useReadingStore } from "../store/reading";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const player = vi.hoisted(() => ({ seekToSentence: vi.fn(), browseChapter: vi.fn() }));
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));
const pdf = vi.hoisted(() => ({ openPdf: vi.fn(), close: vi.fn() }));
vi.mock("../lib/pdf", () => ({ openPdf: pdf.openPdf }));
const api = vi.hoisted(() => ({ positions: null as unknown }));
vi.mock("../api/client", async (orig) => ({
  ...(await orig<object>()),
  getDocumentPositions: () => Promise.resolve(api.positions),
}));

import { PageView } from "./PageView";

const PAGES = 10;
const VIEW = { width: 448, height: 500 }; // pages of 400 x 800

/** One chapter and one block of two sentences per page. */
const text = {
  title: "T",
  page_count: PAGES,
  chapters: Array.from({ length: PAGES }, (_, i) => ({ id: `c${i}`, index: i, title: `C${i}`, level: 1, start_page: i, block_ids: [`b${i}`] })),
  blocks: Array.from({ length: PAGES }, (_, i) => ({
    id: `b${i}`,
    chapter_id: `c${i}`,
    kind: "text",
    page: i,
    skippable: false,
    text: "One. Two.",
    char_start: i * 11,
    char_end: i * 11 + 9,
    sentences: [
      { id: `b${i}:s0`, block_id: `b${i}`, char_start: i * 11, char_end: i * 11 + 4 },
      { id: `b${i}:s1`, block_id: `b${i}`, char_start: i * 11 + 5, char_end: i * 11 + 9 },
    ],
  })),
} as unknown as DocumentText;

const positions: SentencePositions = {
  version: 1,
  pages: Array.from({ length: PAGES }, () => [100, 200] as [number, number]),
  sentences: Object.fromEntries(
    Array.from({ length: PAGES }, (_, i) => [
      [`b${i}:s0`, [[i, 10, 20, 90, 30]]],
      // over two lines, and on to the next page
      [`b${i}:s1`, [[i, 10, 150, 90, 160], [Math.min(i + 1, PAGES - 1), 10, 5, 50, 15]]],
    ]).flat() as never,
  ),
};

describe("PageView", () => {
  let root: Root;
  let container: HTMLDivElement;
  const spotRef = { current: null as (() => string | null) | null };
  const wrap = () => container.querySelector<HTMLElement>(".page-view")!;
  const pages = () => [...container.querySelectorAll<HTMLElement>(".pdf-page")].map((p) => Number(p.dataset.page));
  const current = () => [...container.querySelectorAll<HTMLElement>(".current-sentence")].map((e) => e.dataset.sentenceId);

  beforeEach(() => {
    localStorage.clear();
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(VIEW.width);
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(VIEW.height);
    HTMLElement.prototype.scrollTo = function (this: HTMLElement, o: ScrollToOptions) {
      this.scrollTop = Math.max(0, o.top ?? 0);
      this.dispatchEvent(new Event("scroll"));
    } as never;
    api.positions = positions;
    pdf.close.mockReset();
    pdf.openPdf.mockReset().mockResolvedValue({ pdf: { numPages: PAGES, getPage: () => new Promise(() => {}) }, close: pdf.close });
    player.seekToSentence.mockReset();
    player.browseChapter.mockReset();
    useReaderStore.setState({ text, currentChapterId: "c0", followingPlayback: true, recenterNonce: 0, focusMode: false, textPartial: false });
    useAudioStore.setState({ currentSentenceId: null });
    useBookmarksStore.setState({ docId: "d1", items: [] });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  async function render(props: { startAt?: string | null; hidden?: boolean } = {}) {
    await act(async () => {
      root.render(<PageView text={text} docId="d1" hidden={false} startAt={null} spotRef={spotRef} {...props} />);
    });
  }

  it("mounts only the pages near the viewport, at the size they have", async () => {
    await render();
    expect(pages()).toEqual([0, 1]);
    const first = container.querySelector<HTMLElement>(".pdf-page")!;
    expect([first.style.width, first.style.height]).toEqual(["400px", "800px"]);
    act(() => wrap().scrollTo({ top: 4000 }));
    expect(pages()).toEqual([4, 5]);
  });

  it("opens at the sentence being read and follows it, over a page break too", async () => {
    useAudioStore.setState({ currentSentenceId: "b4:s0" });
    await render();
    expect(current()).toEqual(["b4:s0"]);
    const before = wrap().scrollTop;
    act(() => useAudioStore.setState({ currentSentenceId: "b4:s1" }));
    expect(current()).toEqual(["b4:s1", "b4:s1"]);
    expect(wrap().scrollTop).toBeGreaterThan(before);
  });

  it("stops following when scrolled by hand, and comes back on request", async () => {
    useAudioStore.setState({ currentSentenceId: "b1:s0" });
    await render();
    act(() => void wrap().dispatchEvent(new WheelEvent("wheel", { deltaY: 100 })));
    expect(useReaderStore.getState().followingPlayback).toBe(false);
    act(() => wrap().scrollTo({ top: 6000 }));
    act(() => useAudioStore.setState({ currentSentenceId: "b1:s1" }));
    expect(wrap().scrollTop).toBe(6000);
    act(() => useReaderStore.getState().requestRecenter());
    expect(useReaderStore.getState().followingPlayback).toBe(true);
    expect(current()[0]).toBe("b1:s1");
  });

  it("starts where the text view was, without following", async () => {
    useAudioStore.setState({ currentSentenceId: "b1:s0" });
    await render({ startAt: "b7:s0" });
    expect(pages()).toContain(7);
    expect(useReaderStore.getState().followingPlayback).toBe(false);
    expect(spotRef.current?.()).toBe("b7:s0");
  });

  it("plays from a clicked sentence", async () => {
    await render();
    act(() => container.querySelector<HTMLElement>('[data-sentence-id="b1:s0"]')!.click());
    expect(player.seekToSentence).toHaveBeenCalledWith("b1:s0", 11);
    act(() => container.querySelector<HTMLElement>(".pdf-page")!.click());
    expect(player.seekToSentence).toHaveBeenCalledTimes(1);
  });

  it("goes to a chapter picked from the list, and reports the one on screen", async () => {
    vi.useFakeTimers();
    useAudioStore.setState({ currentSentenceId: "b0:s0" });
    await render();
    act(() => useReaderStore.getState().setCurrentChapter("c6"));
    expect(pages()).toContain(6);
    act(() => void vi.advanceTimersByTime(300));
    expect(player.browseChapter).not.toHaveBeenCalled();
    act(() => wrap().scrollTo({ top: 24 + 816 * 3 + 70 }));
    act(() => void vi.advanceTimersByTime(300));
    expect(player.browseChapter).toHaveBeenCalledWith("c3");
  });

  it("zooms with Ctrl + wheel without stopping to follow, and remembers it", async () => {
    await render();
    act(() => void wrap().dispatchEvent(new WheelEvent("wheel", { deltaY: -60, ctrlKey: true, cancelable: true })));
    const width = parseInt(container.querySelector<HTMLElement>(".pdf-page")!.style.width);
    expect(width).toBeGreaterThan(400);
    expect(useReaderStore.getState().followingPlayback).toBe(true);
    expect(Number(localStorage.getItem("reader.pagesZoom"))).toBeGreaterThan(1);
  });

  it("follows the highlight settings", async () => {
    await render();
    const el = () => container.querySelector<HTMLElement>(".page-view-pages")!;
    expect(el().dataset.highlightStrength).toBe("normal");
    act(() => useReadingStore.getState().setReading({ strength: "strong", highlightSentence: false }));
    expect([el().dataset.highlightStrength, el().dataset.highlightSentence]).toEqual(["strong", "off"]);
    act(() => useReadingStore.getState().resetReading());
    expect(el().dataset.highlightSentence).toBeUndefined();
  });

  it("offers the bookmark menu and marks bookmarked sentences", async () => {
    useBookmarksStore.setState({ items: [{ id: "bm", document_id: "d1", sentence_id: "b0:s0", end_sentence_id: null, lost: false }] as never });
    await render();
    expect([...container.querySelectorAll<HTMLElement>(".page-sentence.bookmarked")].map((e) => e.dataset.sentenceId)).toEqual(["b0:s0"]);
    const menuOn = (id: string) => {
      act(() => void container.querySelector(`[data-sentence-id="${id}"]`)!.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true })));
      return container.querySelector(".sentence-menu")!.textContent;
    };
    expect(menuOn("b0:s0")).toContain("Remove bookmark");
    expect(menuOn("b0:s1")).toContain("Bookmark with note");
  });

  it("shows the pages of a book without positions, and says how to get them", async () => {
    api.positions = { version: 1, pages: [], sentences: {} };
    const getPage = () => Promise.resolve({ getViewport: () => ({ width: 100, height: 200 }), cleanup: () => {}, render: () => ({ promise: new Promise(() => {}), cancel: () => {} }) });
    pdf.openPdf.mockResolvedValue({ pdf: { numPages: 3, getPage }, close: pdf.close });
    await render();
    await act(async () => {});
    expect(pages()).toEqual([0, 1]);
    expect(container.querySelectorAll(".page-sentence")).toHaveLength(0);
    expect(container.querySelector(".page-view-note")?.textContent).toContain("Re-extract text");
  });

  it("reports a file that can't be opened, tries again, and closes it at the end", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    pdf.openPdf.mockRejectedValueOnce(new Error("no"));
    await render();
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("can't be shown");
    await act(async () => container.querySelector<HTMLButtonElement>('[role="alert"] button')!.click());
    expect(pages()).toEqual([0, 1]);
    act(() => root.render(<div />));
    expect(pdf.close).toHaveBeenCalledTimes(1);
  });
});
