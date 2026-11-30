import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GenerationItem, GenerationState } from "../api/types";
import { QueueTab, formatEta } from "./QueueTab";

const h = vi.hoisted(() => ({
  enqueueBatch: vi.fn(),
  dequeue: vi.fn(),
  reorder: vi.fn(),
  setPaused: vi.fn(),
  handlers: {} as Record<string, () => void>,
  state: {} as Record<string, unknown>,
}));

vi.mock("../api/client", () => ({
  docCoverUrl: (id: string) => `/api/docs/${id}/cover`,
}));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: (_u: string, handlers: Record<string, () => void>) => {
    h.handlers = handlers;
    return { close: () => undefined };
  },
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (sel: (s: unknown) => unknown) => sel(h.state),
}));
vi.mock("./CoverThumb", () => ({ CoverThumb: () => <span /> }));

function item(over: Partial<GenerationItem>): GenerationItem {
  return {
    doc_id: "q1",
    title: "Queued",
    position: 0,
    state: "queued",
    engine_id: "kokoro",
    voice_id: "af_heart",
    total: 100,
    ready: 0,
    failed: 0,
    fraction: 0,
    remaining: 100,
    eta_s: null,
    ...over,
  };
}
function gen(items: GenerationItem[], over: Partial<GenerationState> = {}): GenerationState {
  return { items, downloads_paused: false, paused: false, vram_pressure: false, ...over } as GenerationState;
}

describe("QueueTab", () => {
  let root: Root;
  let container: HTMLDivElement;
  const onSelect = vi.fn();
  const onChooseBooks = vi.fn();

  const setGen = (g: GenerationState | null) => {
    h.state.generation = g;
  };
  const mount = async () => {
    await act(async () => root.render(<QueueTab currentDocId={null} onSelect={onSelect} onChooseBooks={onChooseBooks} />));
  };
  const rerender = mount;
  const btn = (text: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === text)!;
  const menuItem = (text: string) =>
    [...container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')].find((b) => b.textContent === text)!;
  const openMenu = async (title: string) =>
    act(async () => container.querySelector<HTMLButtonElement>(`[aria-label="More actions for ${title}"]`)!.click());
  const sections = () => [...container.querySelectorAll(".dl-section-title")].map((e) => e.textContent);

  beforeEach(() => {
    for (const f of [h.enqueueBatch, h.dequeue, h.reorder, h.setPaused]) f.mockReset().mockResolvedValue(undefined);
    h.state = {
      engines: [],
      documents: [
        { id: "g1", has_cover: true, author: "Melville" },
        { id: "q1", has_cover: false },
      ],
      generation: null,
      enqueueGenerationBatch: h.enqueueBatch,
      dequeueGeneration: h.dequeue,
      reorderGeneration: h.reorder,
      setDownloadsPaused: h.setPaused,
      refreshGeneration: vi.fn().mockResolvedValue(undefined),
      saveSettings: vi.fn().mockResolvedValue(undefined),
    };
    onSelect.mockClear();
    onChooseBooks.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("shows the empty state and Choose books fires the select event after navigating", async () => {
    vi.useFakeTimers();
    try {
      setGen(gen([]));
      await mount();
      expect(container.textContent).toContain("Nothing in the queue");
      expect(container.textContent).toContain(
        "Choose books to prepare them for listening, or to send them to your phone.",
      );
      expect(btn("Pause all")).toBeUndefined();
      const events: string[] = [];
      const on = () => events.push("evt");
      window.addEventListener("kotoba:select-books", on);
      const choose = [...container.querySelectorAll("button")].filter((b) => b.textContent === "Choose books");
      expect(choose.length).toBe(2);
      await act(async () => choose[1].click());
      expect(onChooseBooks).toHaveBeenCalled();
      expect(events).toEqual([]);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
      expect(events).toEqual(["evt"]);
      window.removeEventListener("kotoba:select-books", on);
    } finally {
      vi.useRealTimers();
    }
  });

  it("lists Preparing (the active book) and Up next (waiting, with position)", async () => {
    setGen(
      gen([
        item({ doc_id: "w1", title: "Waiting A", position: 0 }),
        item({ doc_id: "g1", title: "Active", position: 1, state: "generating", fraction: 0.38, eta_s: 720 }),
        item({ doc_id: "w2", title: "Waiting B", position: 2 }),
      ]),
    );
    await mount();
    expect(sections()).toEqual(["Preparing 1", "Up next 2"]);
    const rows = [...container.querySelectorAll(".dl-row")].map((r) => r.querySelector(".dl-title")!.textContent);
    expect(rows).toEqual(["Active", "Waiting A", "Waiting B"]);
    const statuses = [...container.querySelectorAll(".dl-status")].map((e) => e.textContent);
    expect(statuses).toEqual(["38% · 12 min left", "#1", "#3"]);
    expect(container.textContent).toContain("Melville");
    const bar = container.querySelector("progress")!;
    expect(bar.getAttribute("aria-valuetext")).toBe("38 percent, 12 min left");
    expect(container.querySelector(".dl-summary")!.textContent).toBe("1 preparing · 2 up next");
    expect(container.textContent).not.toContain("Played recently");
  });

  it("pauses and resumes all", async () => {
    setGen(gen([item({})]));
    await mount();
    await act(async () => btn("Pause all").click());
    expect(h.setPaused).toHaveBeenCalledWith(true);
    setGen(gen([item({ fraction: 0.2 })], { downloads_paused: true }));
    await rerender();
    expect(container.textContent).toContain("Paused · 20%");
    expect(container.querySelector(".dl-summary")!.textContent).toContain("Paused");
    await act(async () => btn("Resume").click());
    expect(h.setPaused).toHaveBeenCalledWith(false);
  });

  it("up next row menu: prepare next, move up/down, open book, remove from queue", async () => {
    setGen(gen([item({ doc_id: "a", title: "A" }), item({ doc_id: "b", title: "B" }), item({ doc_id: "c", title: "C" })]));
    await mount();
    await openMenu("B");
    expect([...container.querySelectorAll('[role="menuitem"]')].map((e) => e.textContent)).toEqual([
      "Prepare next",
      "Move up",
      "Move down",
      "Open book",
      "Remove from queue",
    ]);
    await act(async () => menuItem("Prepare next").click());
    expect(h.enqueueBatch).toHaveBeenCalledWith(["b"], 0);
    await openMenu("B");
    await act(async () => menuItem("Move up").click());
    expect(h.reorder).toHaveBeenCalledWith(["b", "a", "c"]);
    await openMenu("B");
    await act(async () => menuItem("Move down").click());
    expect(h.reorder).toHaveBeenCalledWith(["a", "c", "b"]);
    await openMenu("B");
    await act(async () => menuItem("Open book").click());
    expect(onSelect).toHaveBeenCalledWith("b");
    await openMenu("B");
    await act(async () => menuItem("Remove from queue").click());
    expect(h.dequeue).toHaveBeenCalledWith("b");
    await openMenu("A");
    expect(menuItem("Move up").disabled).toBe(true);
  });

  it("menu closes on Escape and is keyboard navigable", async () => {
    setGen(gen([item({ doc_id: "a", title: "A" })]));
    await mount();
    await openMenu("A");
    const menu = container.querySelector('[role="menu"]')!;
    expect(document.activeElement?.getAttribute("role")).toBe("menuitem");
    await act(async () => {
      menu.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(container.querySelector('[role="menu"]')).toBeNull();
    expect(container.querySelector('[aria-label="More actions for A"]')!.getAttribute("aria-expanded")).toBe("false");
  });

  it("shows 'Stop playback first' on 409", async () => {
    h.dequeue.mockRejectedValue(Object.assign(new Error("conflict"), { status: 409 }));
    setGen(gen([item({ doc_id: "a", title: "A" })]));
    await mount();
    await openMenu("A");
    await act(async () => menuItem("Remove from queue").click());
    expect(container.textContent).toContain("Stop playback first");
  });

  it("puts failed items under Needs attention", async () => {
    setGen(gen([item({ doc_id: "f", title: "Broken", failed: 2 })]));
    await mount();
    expect(sections()).toEqual(["Needs attention 1"]);
    expect(container.textContent).toContain("2 sections couldn't be made");
  });

  it("announces a finished book politely", async () => {
    setGen(gen([item({ doc_id: "a", title: "Dune", state: "generating" })]));
    await mount();
    setGen(gen([]));
    await rerender();
    expect(container.querySelector('[role="status"]')!.textContent).toBe("Finished preparing: Dune");
  });

  it("does not announce a book removed from the queue", async () => {
    setGen(gen([item({ doc_id: "a", title: "Dune" })]));
    await mount();
    await openMenu("Dune");
    await act(async () => menuItem("Remove from queue").click());
    setGen(gen([]));
    await rerender();
    expect(container.querySelector('[role="status"]')!.textContent).toBe("");
  });

  it("formats eta", () => {
    expect(formatEta(20)).toBe("less than a minute left");
    expect(formatEta(65 * 60)).toBe("1 h 5 min left");
    expect(formatEta(null)).toBeNull();
  });

  it("explains balanced mode and switches to Full on request", async () => {
    setGen(gen([item({})], { gpu_mode: "balanced" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).toContain(
      "Books are only prepared in Full GPU mode. Balanced mode prepares just what you\u2019re playing.",
    );
    await act(async () => btn("Use Full mode").click());
    expect(h.state.saveSettings).toHaveBeenCalledWith({ gpu_mode: "full" });
    expect(h.state.refreshGeneration).toHaveBeenCalled();
  });

  it("shows no balanced-mode notice in full mode, when empty, or when paused", async () => {
    const notice = "Books are only prepared in Full GPU mode";
    setGen(gen([item({})], { gpu_mode: "full" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain(notice);
    setGen(gen([], { gpu_mode: "balanced" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain(notice);
    setGen(gen([item({})], { gpu_mode: "balanced", paused: true } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain(notice);
  });
});
