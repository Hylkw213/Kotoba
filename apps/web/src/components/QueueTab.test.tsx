import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GenerationItem, GenerationState } from "../api/types";
import { QueueTab, formatEta, formatPrepared, formatSpan } from "./QueueTab";

const h = vi.hoisted(() => ({
  enqueueBatch: vi.fn(),
  dequeue: vi.fn(),
  reorder: vi.fn(),
  setPaused: vi.fn(),
  retry: vi.fn(),
  durations: vi.fn(),
  handlers: {} as Record<string, () => void>,
  state: {} as Record<string, unknown>,
}));

vi.mock("../api/client", () => ({
  docCoverUrl: (id: string) => `/api/docs/${id}/cover`,
  getChunkDurations: (...a: unknown[]) => h.durations(...a),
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
    for (const f of [h.enqueueBatch, h.dequeue, h.reorder, h.setPaused, h.retry]) f.mockReset().mockResolvedValue(undefined);
    h.state = {
      engines: [],
      documents: [
        { id: "g1", has_cover: true, author: "Melville", cover_version: 3 },
        { id: "q1", has_cover: false },
      ],
      generation: null,
      enqueueGenerationBatch: h.enqueueBatch,
      dequeueGeneration: h.dequeue,
      reorderGeneration: h.reorder,
      setDownloadsPaused: h.setPaused,
      retryGeneration: h.retry,
      loadLibrary: vi.fn().mockResolvedValue(undefined),
      refreshGeneration: vi.fn().mockResolvedValue(undefined),
      saveSettings: vi.fn().mockResolvedValue(undefined),
    };
    h.durations.mockReset().mockRejectedValue(new Error("none"));
    window.localStorage.clear();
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
      expect(container.querySelector(".dl-hero")).toBeNull();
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

  it("shows a banner for the active book and Up next with positions", async () => {
    setGen(
      gen(
        [
          item({ doc_id: "w1", title: "Waiting A", position: 0 }),
          item({ doc_id: "g1", title: "Active", position: 1, state: "generating", fraction: 0.38, eta_s: 720, ready: 38, total: 100 }),
          item({ doc_id: "w2", title: "Waiting B", position: 2, fraction: 0.04 }),
        ],
        { rate_chunks_per_s: 0.5 } as Partial<GenerationState>,
      ),
    );
    await mount();
    const hero = container.querySelector(".dl-hero")!;
    expect(hero.getAttribute("data-doc-id")).toBe("g1");
    expect(hero.textContent).toContain("Active");
    expect(hero.textContent).toContain("Melville");
    expect(hero.textContent).toContain("Preparing");
    expect(hero.textContent).toContain("38%");
    expect(hero.textContent).toContain("Time left");
    expect(hero.textContent).toContain("12 min");
    expect(hero.textContent).toContain("38 of 100 parts");
    expect(hero.querySelector(".dl-hero-bg")!.getAttribute("src")).toBe("/api/docs/g1/cover?v=3");
    expect(sections()).toEqual(["Up next 2"]);
    const rows = [...container.querySelectorAll(".dl-row")].map((r) => r.querySelector(".dl-title")!.textContent);
    expect(rows).toEqual(["Waiting A", "Waiting B"]);
    expect([...container.querySelectorAll(".dl-position")].map((e) => e.textContent)).toEqual(["#1", "#3"]);
    expect(container.textContent).toContain("4% prepared");
    expect(container.textContent).not.toContain("Needs attention");
  });

  it("lists the other books being prepared under the banner, each with its own progress", async () => {
    setGen(
      gen([
        item({ doc_id: "g1", title: "First", position: 0, state: "generating", fraction: 0.5, eta_s: 600, ready: 50, total: 100 }),
        item({ doc_id: "g2", title: "Second", position: 1, state: "generating", fraction: 0.25, eta_s: 1800, ready: 25, total: 100 }),
        item({ doc_id: "g3", title: "Third", position: 2, state: "generating", fraction: 0.1, eta_s: null, ready: 10, total: 100 }),
        item({ doc_id: "w1", title: "Waiting", position: 3 }),
      ]),
    );
    await mount();
    expect(container.querySelector(".dl-hero")!.getAttribute("data-doc-id")).toBe("g1");
    expect(sections()).toEqual(["Preparing 2", "Up next 1"]);
    const preparing = container.querySelector('section[aria-label="Preparing"]')!;
    const rows = [...preparing.querySelectorAll(".dl-row")];
    expect(rows.map((r) => r.querySelector(".dl-title")!.textContent)).toEqual(["Second", "Third"]);
    expect(rows[0].querySelector("progress")!.getAttribute("value")).toBe("25");
    expect(rows[0].textContent).toContain("25%");
    expect(rows[0].textContent).toContain("30 min left");
    expect(rows[1].textContent).toContain("10%");
    expect(rows[1].textContent).not.toContain("left");
    const upNext = container.querySelector('section[aria-label="Up next"]')!;
    expect([...upNext.querySelectorAll(".dl-title")].map((e) => e.textContent)).toEqual(["Waiting"]);
  });

  it("shows '3 at once' in the toolbar only when several books are prepared", async () => {
    const three = [1, 2, 3].map((n) => item({ doc_id: `g${n}`, title: `G${n}`, state: "generating", position: n }));
    setGen(gen(three));
    await mount();
    expect(container.querySelector(".dl-summary")!.textContent).toContain("3 at once");
    setGen(gen([three[0]]));
    await rerender();
    expect(container.querySelector(".dl-summary")!.textContent).not.toContain("at once");
  });

  it("has no Preparing list when only one book is being prepared", async () => {
    setGen(gen([item({ doc_id: "g1", state: "generating" }), item({ doc_id: "w1", title: "W" })]));
    await mount();
    expect(container.querySelector('section[aria-label="Preparing"]')).toBeNull();
  });

  it("the cog opens queue settings, on the banner or (empty queue) in the toolbar", async () => {
    const open = vi.fn();
    const mountWith = async () => {
      await act(async () => {
        root.render(<QueueTab currentDocId={null} onSelect={onSelect} onChooseBooks={onChooseBooks} onOpenQueueSettings={open} />);
      });
    };
    setGen(gen([item({ doc_id: "g1", state: "generating" })]));
    await mountWith();
    const inHero = container.querySelector<HTMLButtonElement>('.dl-hero [aria-label="Queue settings"]')!;
    await act(async () => inHero.click());
    expect(open).toHaveBeenCalledTimes(1);
    setGen(gen([]));
    await mountWith();
    expect(container.querySelector(".dl-hero")).toBeNull();
    await act(async () => container.querySelector<HTMLButtonElement>('.dl-toolbar [aria-label="Queue settings"]')!.click());
    expect(open).toHaveBeenCalledTimes(2);
  });

  it("derives prepared audio length and speed from the chunk durations", async () => {
    h.durations.mockResolvedValue({ base_speed: 1, durations: [60, 60, 60, null, null] });
    setGen(
      gen([item({ doc_id: "g1", title: "Active", state: "generating", ready: 3, total: 10, fraction: 0.3, eta_s: 3600 })], {
        rate_chunks_per_s: 0.05,
      } as Partial<GenerationState>),
    );
    await mount();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 20));
    });
    const hero = container.querySelector(".dl-hero")!;
    expect(hero.textContent).toContain("3 min of 10 min");
    expect(hero.textContent).toContain("Speed");
    expect(hero.textContent).toContain("3.0\u00d7 real time");
  });

  it("pauses and resumes from the banner button", async () => {
    setGen(gen([item({ state: "generating" })]));
    await mount();
    const pause = container.querySelector<HTMLButtonElement>(".dl-hero-pause")!;
    expect(pause.getAttribute("aria-label")).toBe("Pause preparing");
    await act(async () => pause.click());
    expect(h.setPaused).toHaveBeenCalledWith(true);
    setGen(gen([item({ fraction: 0.2 })], { downloads_paused: true }));
    await rerender();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Paused");
    expect(container.querySelector(".dl-hero-pct")!.textContent).toBe("20%");
    await act(async () => container.querySelector<HTMLButtonElement>(".dl-hero-pause")!.click());
    expect(h.setPaused).toHaveBeenCalledWith(false);
  });

  it("up next row menu: prepare next, move up/down, open book, remove from queue", async () => {
    setGen(
      gen([
        item({ doc_id: "g", title: "G", state: "generating" }),
        item({ doc_id: "a", title: "A" }),
        item({ doc_id: "b", title: "B" }),
        item({ doc_id: "c", title: "C" }),
      ]),
    );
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
    expect(h.reorder).toHaveBeenCalledWith(["g", "b", "a", "c"]);
    await openMenu("B");
    await act(async () => menuItem("Move down").click());
    expect(h.reorder).toHaveBeenCalledWith(["g", "a", "c", "b"]);
    await openMenu("B");
    await act(async () => menuItem("Open book").click());
    expect(onSelect).toHaveBeenCalledWith("b");
    await openMenu("B");
    await act(async () => menuItem("Remove from queue").click());
    expect(h.dequeue).toHaveBeenCalledWith("b");
    await openMenu("C");
    expect(menuItem("Move down").disabled).toBe(true);
  });

  it("menu closes on Escape and is keyboard navigable", async () => {
    setGen(gen([item({ doc_id: "g", state: "generating" }), item({ doc_id: "a", title: "A" })]));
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
    setGen(gen([item({ doc_id: "g", state: "generating" }), item({ doc_id: "a", title: "A" })]));
    await mount();
    await openMenu("A");
    await act(async () => menuItem("Remove from queue").click());
    expect(container.textContent).toContain("Stop playback first");
  });

  it("says Nothing up next when only the banner book is queued", async () => {
    setGen(gen([item({ state: "generating" })]));
    await mount();
    expect(container.textContent).toContain("Nothing up next");
  });

  it("shows failed parts on the row with a Retry button, no Needs attention section", async () => {
    setGen(gen([item({ doc_id: "g", state: "generating" }), item({ doc_id: "f", title: "Broken", failed: 2 })]));
    await mount();
    expect(container.textContent).not.toContain("Needs attention");
    expect(container.querySelector('[data-doc-id="f"]')!.textContent).toContain("2 parts couldn't be prepared");
    await act(async () => btn("Retry").click());
    expect(h.retry).toHaveBeenCalledWith("f");
  });

  it("shows a failed banner book with Retry too", async () => {
    setGen(gen([item({ doc_id: "f", state: "generating", failed: 1 })]));
    await mount();
    expect(container.querySelector(".dl-hero")!.textContent).toContain("1 part couldn't be prepared");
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

  it("holds the first up-next book in the banner in Balanced mode and offers Full mode", async () => {
    setGen(gen([item({ doc_id: "g1" })], { gpu_mode: "balanced" } as Partial<GenerationState>));
    await mount();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Waiting for Full GPU mode");
    expect(container.textContent).toContain("Balanced mode prepares just what you\u2019re playing.");
    await act(async () => btn("Use Full mode").click());
    expect(h.state.saveSettings).toHaveBeenCalledWith({ gpu_mode: "full" });
    expect(h.state.refreshGeneration).toHaveBeenCalled();
  });

  it("shows no balanced notice in Full mode, while generating, or when paused in settings", async () => {
    const notice = "Waiting for Full GPU mode";
    setGen(gen([item({})], { gpu_mode: "full" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain(notice);
    setGen(gen([item({ state: "generating" })], { gpu_mode: "balanced" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain(notice);
    setGen(gen([item({})], { gpu_mode: "balanced", paused: true } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain(notice);
    expect(container.textContent).toContain("Preparing is paused in Settings.");
  });

  it("lists Completed most recent first, Listen opens the book, Clear all hides them", async () => {
    const now = Date.now();
    const iso = (msAgo: number) => new Date(now - msAgo).toISOString();
    (h.state.documents as unknown[]).push(
      { id: "c1", title: "Old", has_cover: false, prepared_at: iso(5 * 86_400_000) },
      { id: "c2", title: "New", has_cover: false, prepared_at: iso(60_000) },
    );
    setGen(gen([]));
    await mount();
    expect(sections()).toEqual(["Completed 2"]);
    expect([...container.querySelectorAll(".dl-row .dl-title")].map((e) => e.textContent)).toEqual(["New", "Old"]);
    expect(container.querySelector(".dl-prepared")!.textContent).toMatch(/^Prepared today \d\d:\d\d$/);
    await act(async () => btn("Listen").click());
    expect(onSelect).toHaveBeenCalledWith("c2");
    await act(async () => btn("Clear all").click());
    expect(container.textContent).not.toContain("Completed");
    expect(window.localStorage.getItem("kotoba.queue.completedClearedBefore")).not.toBeNull();
    await rerender();
    expect(container.textContent).not.toContain("Completed");
  });

  it("caps Completed at 20 and skips books still in the queue", async () => {
    const docs = h.state.documents as unknown[];
    for (let i = 0; i < 25; i++) {
      docs.push({ id: `c${i}`, title: `B${i}`, has_cover: false, prepared_at: new Date(Date.now() - i * 1000).toISOString() });
    }
    setGen(gen([item({ doc_id: "c0", state: "generating" })]));
    await mount();
    expect(container.querySelectorAll('[aria-label="Completed"] .dl-row').length).toBe(20);
    expect(container.querySelector('[aria-label="Completed"] [data-doc-id="c0"]')).toBeNull();
  });

  it("formats spans and prepared dates", () => {
    expect(formatSpan(65 * 60)).toBe("1 h 5 min");
    expect(formatSpan(10)).toBe("under a minute");
    expect(formatSpan(null)).toBeNull();
    const now = new Date(2026, 10, 30, 15, 0);
    expect(formatPrepared(new Date(2026, 10, 30, 12, 13).toISOString(), now)).toMatch(/^Prepared today /);
    expect(formatPrepared(new Date(2026, 10, 29, 18, 2).toISOString(), now)).toMatch(/^Prepared yesterday /);
    expect(formatPrepared(new Date(2026, 10, 20, 9, 0).toISOString(), now)).toMatch(/^Prepared .*20/);
  });
});
