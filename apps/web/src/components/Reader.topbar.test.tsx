import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useReaderStore } from "../store/reader";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("./TextView", () => ({ TextView: () => <div data-testid="text-view" /> }));
vi.mock("./PageView", () => ({ PageView: () => <div data-testid="page-view" /> }));
vi.mock("./KeyboardShortcuts", () => ({ KeyboardShortcuts: () => null }));
vi.mock("./BookmarksHost", () => ({ BookmarksHost: () => null }));
vi.mock("../api/sse", () => ({
  subscribeToEvents: () => ({ close: () => {} }),
  docEventsUrl: (id: string) => `/api/docs/${id}/events`,
  globalEventsUrl: () => "/api/events",
}));
const browseChapter = vi.hoisted(() => vi.fn());
vi.mock("../player/PlayerContext", () => ({
  usePlayer: () => ({ browseChapter, isBlockSkipped: (id: string) => id === "b-front" }),
}));

import { Reader } from "./Reader";
import { formatChapterLength } from "./chapterLengths";
import { useAudioStore } from "../store/audio";

const doc = {
  id: "d1",
  title: "A Long Book Title",
  status: "ready",
  has_cover: false,
  ephemeral: false,
} as never;

const text = {
  title: "A Long Book Title",
  page_count: 3,
  chapters: [
    { id: "c-front", index: 0, title: "Cover", level: 1, start_page: 1, block_ids: ["b-front"] },
    { id: "c1", index: 1, title: "One", level: 1, start_page: 2, block_ids: ["b1"] },
  ],
  blocks: [],
} as never;

describe("Reader top bar and chapter list", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    useReaderStore.setState({
      currentDoc: doc,
      text,
      chunks: [{ id: "k1" }] as never,
      currentChapterId: "c1",
      focusMode: false,
      synthesisProgress: {
        d1: { per_chapter: [{ chapter_id: "c1", total: 10, ready: 10 }] },
      } as never,
      refreshSynthesisProgress: async () => {},
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  function render(mode: "listen" | "read" = "read", onChange = vi.fn(), onClose = vi.fn()) {
    act(() => {
      root.render(<Reader listenMode={mode} onListenModeChange={onChange} onClose={onClose} />);
    });
    return { onChange, onClose };
  }

  it("puts title, Listen / Read & Listen switch and focus + close icon buttons in the top bar", () => {
    const { onChange, onClose } = render();
    const bar = container.querySelector(".reader-topbar")!;
    expect(bar.querySelector(".reader-topbar-title")?.textContent).toBe("A Long Book Title");
    const tabs = Array.from(bar.querySelectorAll<HTMLButtonElement>('[role="tab"]'));
    expect(tabs.map((t) => t.textContent)).toEqual(["Listen", "Read & Listen"]);
    expect(tabs[1].getAttribute("aria-selected")).toBe("true");
    act(() => tabs[0].click());
    expect(onChange).toHaveBeenCalledWith("listen");
    expect(bar.querySelector(".reader-focus-button svg")).toBeTruthy();
    expect(bar.querySelector(".reader-close-button svg")).toBeTruthy();
    expect(bar.querySelector(".reader-close-button")?.textContent).toBe("");
    act(() => bar.querySelector<HTMLButtonElement>(".reader-close-button")!.click());
    expect(onClose).toHaveBeenCalledTimes(1);
    act(() => bar.querySelector<HTMLButtonElement>(".reader-focus-button")!.click());
    expect(useReaderStore.getState().focusMode).toBe(true);
  });

  it("has a Text / Pages switch for a PDF only, remembered for that book", async () => {
    localStorage.clear();
    const tabs = () => Array.from(container.querySelectorAll<HTMLButtonElement>('.reader-topbar [role="tab"]'));
    useReaderStore.setState({ currentDoc: { ...(doc as object), format: "epub" } as never });
    render();
    expect(tabs().map((t) => t.textContent)).toEqual(["Listen", "Read & Listen"]);

    act(() => useReaderStore.setState({ currentDoc: { ...(doc as object), format: "pdf" } as never }));
    expect(tabs().map((t) => t.textContent)).toEqual(["Listen", "Read & Listen", "Text", "Pages"]);
    expect(container.querySelector('[data-testid="text-view"]')).toBeTruthy();
    await act(async () => tabs()[3].click());
    await act(async () => {});
    expect(container.querySelector('[data-testid="page-view"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="text-view"]')).toBeNull();

    act(() => root.unmount());
    root = createRoot(container);
    render();
    await act(async () => {});
    expect(tabs()[3].getAttribute("aria-selected")).toBe("true");
    act(() => useReaderStore.setState({ currentDoc: { ...(doc as object), id: "d2", format: "pdf" } as never }));
    expect(tabs()[2].getAttribute("aria-selected")).toBe("true");
    render("listen");
    expect(tabs().map((t) => t.textContent)).toEqual(["Listen", "Read & Listen"]);
    localStorage.clear();
  });

  it("puts the audio-mode button at the right of the title, inside the start group", () => {
    useReaderStore.setState({ currentDoc: { ...(doc as object), audio_mode: "stream" } as never });
    render();
    const start = container.querySelector(".reader-topbar-start")!;
    const kids = Array.from(start.children);
    expect(kids[kids.length - 2].classList.contains("reader-topbar-title")).toBe(true);
    const last = kids[kids.length - 1];
    expect(last.classList.contains("reader-audio-mode")).toBe(true);
    expect(last.querySelector(".reader-audio-mode-button")).not.toBeNull();
    expect(container.querySelector(".reader-topbar-end .reader-audio-mode-button")).toBeNull();
  });

  function openChapters() {
    const btn = container.querySelector<HTMLButtonElement>(".reader-topbar .reader-chapters-button")!;
    act(() => btn.click());
    return btn;
  }

  it("has a Search button left of the Chapters button, left of the focus button, and no chapter column", () => {
    render();
    const end = container.querySelector(".reader-topbar-end")!;
    const btns = Array.from(end.querySelectorAll("button"));
    expect(btns.map((b) => b.getAttribute("aria-label"))).toEqual([
      "Bookmarks (0)",
      "Search this book (Ctrl+F)",
      "Reading settings",
      "Chapters",
      "Focus mode: hide the sidebar",
      "Close document",
    ]);
    expect(btns[1].getAttribute("aria-haspopup")).toBe("dialog");
    expect(btns[1].getAttribute("aria-expanded")).toBe("false");
    expect(btns[3].getAttribute("aria-haspopup")).toBe("menu");
    expect(btns[3].getAttribute("aria-expanded")).toBe("false");
    expect(container.querySelector(".chapter-nav, .panel-divider")).toBeNull();
  });

  it("has no Search button while the book is still extracting", () => {
    act(() => useReaderStore.setState({ currentDoc: { ...(doc as object), status: "extracting" } as never, text: null }));
    render();
    expect(container.querySelector(".book-search-button")).toBeNull();
  });

  it("opens a popover listing chapters with the current one, generated check and skipped label", () => {
    render();
    const btn = openChapters();
    expect(btn.getAttribute("aria-expanded")).toBe("true");
    const items = Array.from(container.querySelectorAll<HTMLElement>(".chapters-menu-item"));
    expect(items.map((i) => i.querySelector(".chapters-menu-item-title")?.textContent)).toEqual(["Cover", "One"]);
    expect(items[0].classList.contains("ui-menu-item--muted")).toBe(true);
    expect(container.querySelector(".chapters-menu-badge")).toBeNull();
    expect(container.querySelector(".chapters-menu-item svg")).toBeNull();
    expect(container.querySelector(".chapters-menu-popover")?.textContent).not.toMatch(/%|Skipped/);
    expect(items[1].classList.contains("ui-menu-item--current")).toBe(true);
    expect(items[1].getAttribute("aria-current")).toBe("true");
  });

  it("tags chapters in another language than the book", () => {
    useReaderStore.setState({
      currentDoc: { ...(doc as object), language: "en" } as never,
      text: {
        ...(text as object),
        chapters: [
          { id: "c-front", index: 0, title: "Cover", level: 1, start_page: 1, block_ids: [], language: null },
          { id: "c1", index: 1, title: "One", level: 1, start_page: 2, block_ids: [], language: "en-GB" },
          { id: "c2", index: 2, title: "Uno", level: 1, start_page: 3, block_ids: [], language: "es" },
        ],
      } as never,
    });
    render();
    openChapters();
    const tags = Array.from(container.querySelectorAll<HTMLElement>(".chapters-menu-language"));
    expect(tags.map((t) => [t.textContent, t.getAttribute("aria-label")])).toEqual([["es", "in Spanish"]]);
    expect(tags[0].closest(".chapters-menu-item")?.getAttribute("title")).toBe("Uno (Spanish)");
  });

  it("shows each chapter's length in minutes from the chunk durations", () => {
    useReaderStore.setState({
      chunks: [
        { id: "k0", chapter_id: "c-front" },
        { id: "k1", chapter_id: "c1" },
        { id: "k2", chapter_id: "c1" },
      ] as never,
    });
    useAudioStore.setState({ chunkDurationsS: [20, 360, 360] });
    render();
    openChapters();
    const lens = Array.from(container.querySelectorAll(".chapters-menu-item")).map(
      (i) => i.querySelector(".chapters-menu-length")?.textContent,
    );
    expect(lens).toEqual(["<1 min", "12 min"]);
    useAudioStore.setState({ chunkDurationsS: null });
  });

  it("chapter lengths are full 1x lengths, unaffected by the doc speed", () => {
    useReaderStore.setState({
      currentDoc: { ...(doc as object), speed: 1.5 } as never,
      chunks: [
        { id: "k0", chapter_id: "c-front" },
        { id: "k1", chapter_id: "c1" },
        { id: "k2", chapter_id: "c1" },
      ] as never,
    });
    useAudioStore.setState({ chunkDurationsS: [20, 360, 360] });
    render();
    openChapters();
    const lens = Array.from(container.querySelectorAll(".chapters-menu-item")).map(
      (i) => i.querySelector(".chapters-menu-length")?.textContent,
    );
    expect(lens).toEqual(["<1 min", "12 min"]);
    useAudioStore.setState({ chunkDurationsS: null });
  });

  it("formats lengths", () => {
    expect(formatChapterLength(30)).toBe("<1 min");
    expect(formatChapterLength(12 * 60)).toBe("12 min");
    expect(formatChapterLength(65 * 60)).toBe("1 h 05 min");
  });

  it("clicking a chapter jumps there and closes the popover; Escape closes too", () => {
    render();
    openChapters();
    act(() => container.querySelectorAll<HTMLElement>(".chapters-menu-item")[0].click());
    expect(browseChapter).toHaveBeenCalledWith("c-front", { follow: true });
    expect(container.querySelector(".chapters-menu-popover")).toBeNull();
    openChapters();
    expect(container.querySelector(".chapters-menu-popover")).not.toBeNull();
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(container.querySelector(".chapters-menu-popover")).toBeNull();
  });

  it("arrow keys move focus between chapter rows", () => {
    render();
    openChapters();
    const pop = container.querySelector<HTMLElement>(".chapters-menu-popover")!;
    const items = Array.from(pop.querySelectorAll<HTMLElement>(".chapters-menu-item"));
    expect(document.activeElement).toBe(items[1]);
    act(() => {
      items[1].dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    });
    expect(document.activeElement).toBe(items[0]);
  });

  it("Listen mode shows the now-playing view and hides the text; focus mode keeps the Chapters button", () => {
    render("listen");
    expect(container.querySelector(".listen-view-title")?.textContent).toBe("A Long Book Title");
    expect(container.querySelector(".listen-view-chapter")?.textContent).toBe("One");
    expect(container.querySelector<HTMLElement>(".reader-column-wrap")!.hidden).toBe(true);
    act(() => useReaderStore.setState({ focusMode: true }));
    render("listen");
    expect(container.querySelector(".reader-chapters-button")).toBeTruthy();
  });

  it("keeps the top bar (and close) while the book is still extracting", () => {
    act(() => useReaderStore.setState({ currentDoc: { ...(doc as object), status: "extracting" } as never }));
    render();
    expect(container.querySelector(".reader-close-button")).toBeTruthy();
    expect(container.querySelector(".reader-topbar-title")?.textContent).toBe("A Long Book Title");
    expect(container.querySelector('[role="tab"]')).not.toBeNull();
    expect(container.querySelector(".reader-chapters-button")).toBeNull();
    const body = container.querySelector(".reader")!;
    expect(body.getAttribute("aria-busy")).toBe("true");
    expect(body.textContent).toContain("Loading A Long Book Title");
    expect(body.querySelector(".reader-loading-title")?.textContent).toBe("A Long Book Title");
  });

  it("shows the opening book's title in the top bar before its document has loaded", () => {
    act(() =>
      useReaderStore.setState({
        currentDoc: null,
        text: null,
        currentDocId: "d1",
        documents: [{ id: "d1", title: "Opening Book", has_cover: false, status: "ready" }] as never,
      }),
    );
    render();
    expect(container.querySelector(".reader-topbar-title")?.textContent).toBe("Opening Book");
    expect(container.querySelector(".reader")!.getAttribute("aria-busy")).toBe("true");
  });

  it("shows a calm error panel with Try again and Back to library when opening failed", () => {
    const openDocument = vi.fn(async () => {});
    useReaderStore.setState({
      currentDocId: "d1",
      currentDoc: null,
      text: null,
      chunks: [],
      docLoading: false,
      openError: "Kotoba's engine didn't respond in time.",
      openDocument,
      documents: [{ id: "d1", title: "A Long Book Title" }] as never,
    });
    const { onClose } = render();
    expect(container.querySelector(".reader-topbar-title")?.textContent).toBe("A Long Book Title");
    const panel = container.querySelector(".reader-open-error")!;
    expect(panel.querySelector("h2")?.textContent).toBe("Couldn\u2019t open this book".replace("\u2019", "'"));
    expect(panel.querySelector("p")?.textContent).toBe("Kotoba's engine didn't respond in time.");
    const [retry, back] = Array.from(panel.querySelectorAll("button"));
    expect(retry.textContent).toBe("Try again");
    act(() => retry.click());
    expect(openDocument).toHaveBeenCalledWith("d1");
    act(() => back.click());
    expect(onClose).toHaveBeenCalledTimes(1);
    useReaderStore.setState({ openError: null });
  });
});
