import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GenerationItem, GenerationState } from "../api/types";
import { storeQueueSpeedStat } from "../lib/queueSpeedStat";
import { QueueTab, formatAudioPerMinute, formatPrepared, formatSpan } from "./QueueTab";

const h = vi.hoisted(() => ({
  enqueueBatch: vi.fn(),
  dequeue: vi.fn(),
  reorder: vi.fn(),
  prepareNow: vi.fn(),
  setPaused: vi.fn(),
  retry: vi.fn(),
  durations: vi.fn(),
  failures: vi.fn(),
  handlers: {} as Record<string, (p?: unknown) => void>,
  pool: null as Record<string, unknown> | null,
  state: {} as Record<string, unknown>,
}));

vi.mock("../api/client", () => ({
  docCoverUrl: (id: string) => `/api/docs/${id}/cover`,
  getChunkDurations: (...a: unknown[]) => h.durations(...a),
  getSynthesisFailures: (...a: unknown[]) => h.failures(...a),
  getLogsLocation: () => Promise.resolve({ dir: "/logs", files: ["api.log"], version: "1.2.3" }),
  getEnginePool: () => (h.pool ? Promise.resolve(h.pool) : Promise.reject(new Error("no pool"))),
}));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: (_u: string, handlers: Record<string, (p?: unknown) => void>) => {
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
    waits_for_voice: false,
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
  const sections = () => [...container.querySelectorAll(".ui-section-title")].map((e) => e.textContent);

  beforeEach(() => {
    h.pool = null;
    for (const f of [h.enqueueBatch, h.dequeue, h.reorder, h.prepareNow, h.setPaused, h.retry]) f.mockReset().mockResolvedValue(undefined);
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
      prepareGenerationNow: h.prepareNow,
      setDownloadsPaused: h.setPaused,
      retryGeneration: h.retry,
      loadLibrary: vi.fn().mockResolvedValue(undefined),
      refreshGeneration: vi.fn().mockResolvedValue(undefined),
      saveSettings: vi.fn().mockResolvedValue(undefined),
    };
    h.durations.mockReset().mockRejectedValue(new Error("none"));
    h.failures.mockReset().mockResolvedValue([
      { chunk_id: "c7", index: 6, chapter_title: "Chapter 2", text: "Some text that broke.", error: "RuntimeError: boom", attempts: 5, updated_at: "2026-11-30T10:00:00+00:00" },
    ]);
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

  it("loads the books again when it opens, for those that finished meanwhile", async () => {
    h.state.libraryLoaded = true;
    await mount();
    await rerender();
    expect(h.state.loadLibrary).toHaveBeenCalledTimes(1);
  });

  it("doesn't load the books a second time while the app still does", async () => {
    await mount();
    h.state.libraryLoaded = true;
    await rerender();
    expect(h.state.loadLibrary).not.toHaveBeenCalled();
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

  it("gives a book without a cover the plain banner", async () => {
    setGen(gen([item({ doc_id: "q1", title: "No cover", position: 0, state: "generating", fraction: 0.1 })]));
    await mount();
    const hero = container.querySelector(".dl-hero")!;
    expect(hero.classList.contains("has-cover")).toBe(false);
    expect(hero.querySelector(".dl-hero-bg")).toBeNull();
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
    // Steam-style band: the book's cover fills the banner behind the text.
    expect(hero.classList.contains("has-cover")).toBe(true);
    expect(hero.querySelector(".dl-hero-bg")?.getAttribute("src")).toContain("g1");
    expect(sections()).toEqual(["Up next 2"]);
    const rows = [...container.querySelectorAll(".dl-row")].map((r) => r.querySelector(".ui-item-title button")!.textContent);
    expect(rows).toEqual(["Waiting A", "Waiting B"]);
    expect([...container.querySelectorAll(".dl-position")].map((e) => e.textContent)).toEqual(["#1", "#3"]);
    expect(container.textContent).toContain("4% prepared");
    expect(container.textContent).not.toContain("Needs attention");
  });

  it("never shows two books being prepared, whatever the api says", async () => {
    const two = [1, 2].map((n) => item({ doc_id: `g${n}`, title: `G${n}`, state: "generating", position: n - 1 }));
    setGen(gen(two));
    await mount();
    expect(container.querySelector(".dl-hero")!.getAttribute("data-doc-id")).toBe("g1");
    expect(container.querySelector(".dl-summary")!.textContent).toBe("2 in the queue");
    expect(sections()).toEqual(["Up next 1"]);
  });

  it("says that it waits while the book's voice isn't running", async () => {
    setGen(gen([item({ doc_id: "g1", state: "generating" })]));
    h.state.engines = [{ id: "kokoro", availability: "unreachable" }, { id: "other", availability: "ready" }];
    await mount();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Waiting");
    expect(container.querySelector(".dl-hero")!.textContent).toContain("Waiting for the voice to start again.");
    h.state.engines = [{ id: "kokoro", availability: "ready" }, { id: "other", availability: "unreachable" }];
    await rerender();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Preparing");
  });

  it("follows the book that is read on the CPU while the graphics card is full", async () => {
    vi.useFakeTimers();
    try {
      const listened = item({ doc_id: "g1", title: "A", position: 0, state: "generating", eta_s: 3600 });
      const held = { paused: true, vram_pressure: true, playing_doc_id: "g1" };
      setGen(gen([listened, item({ position: 1 })], held));
      await mount();
      expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Preparing");
      expect(container.querySelector(".dl-hero")!.textContent).not.toContain("Time left");
      const refresh = h.state.refreshGeneration as ReturnType<typeof vi.fn>;
      refresh.mockClear();
      await act(async () => vi.advanceTimersByTime(3000));
      expect(refresh).toHaveBeenCalled();
      setGen(gen([{ ...listened, state: "queued" }], held));
      await rerender();
      expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Paused");
      expect(container.querySelector(".dl-hero")!.textContent).toContain("Waiting for another app");
    } finally {
      vi.useRealTimers();
    }
  });

  it("says which program holds the number of engines down", async () => {
    h.pool = { running: 1, desired: 1, auto_available: false, reason: "busy", busy_with: "another program" };
    setGen(gen([item({ doc_id: "g1", state: "generating" }), item({ doc_id: "w1" })]));
    await mount();
    expect(container.querySelector(".dl-summary")!.textContent).toBe(
      "2 in the queue · 1 engine while another program uses the graphics card",
    );
  });

  it("shows how many engines are running while a book is being prepared, live from engines.pool", async () => {
    h.pool = { running: 3, desired: 3, auto_available: true, reason: "available" };
    setGen(gen([item({ doc_id: "g1", state: "generating" }), item({ doc_id: "w1", title: "W" })]));
    await mount();
    const summary = () => container.querySelector(".dl-summary")!.textContent;
    expect(summary()).toBe("2 in the queue · 3 engines");
    await act(async () => h.handlers["engines.pool"]({ running: 1, desired: 1, auto_available: true, reason: "low_vram" }));
    expect(summary()).toBe("2 in the queue · 1 engine");
  });

  it("has no Preparing list when only one book is being prepared", async () => {
    setGen(gen([item({ doc_id: "g1", state: "generating" }), item({ doc_id: "w1", title: "W" })]));
    await mount();
    expect(container.querySelector('section[aria-label="Preparing"]')).toBeNull();
  });

  it("the cog opens queue settings from the toolbar, never from the banner", async () => {
    const open = vi.fn();
    const mountWith = async () => {
      await act(async () => {
        root.render(<QueueTab currentDocId={null} onSelect={onSelect} onChooseBooks={onChooseBooks} onOpenQueueSettings={open} />);
      });
    };
    setGen(gen([item({ doc_id: "g1", state: "generating" })]));
    await mountWith();
    expect(container.querySelector('.dl-hero [aria-label="Queue settings"]')).toBeNull();
    await act(async () => container.querySelector<HTMLButtonElement>('.dl-toolbar [aria-label="Queue settings"]')!.click());
    expect(open).toHaveBeenCalledTimes(1);
    setGen(gen([]));
    await mountWith();
    await act(async () => container.querySelector<HTMLButtonElement>('.dl-toolbar [aria-label="Queue settings"]')!.click());
    expect(open).toHaveBeenCalledTimes(2);
  });

  it("puts the tools in the page header when given one", async () => {
    setGen(gen([]));
    await act(async () => {
      root.render(
        <QueueTab
          currentDocId={null}
          onSelect={onSelect}
          onOpenQueueSettings={() => {}}
          header={(tools) => <header className="test-header">{tools}</header>}
        />,
      );
    });
    expect(container.querySelector(".test-header [aria-label=\"Queue settings\"]")).not.toBeNull();
    expect(container.querySelector(".dl-toolbar")).toBeNull();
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
    expect(hero.textContent).not.toContain("per minute");
    expect(hero.textContent).not.toContain("real time");

    for (const [stat, text] of [
      ["audio", "Audio per minute3.0 min"],
      ["realtime", "3.0\u00d7 real time"],
      ["parts", "Parts per minute3.0"],
    ] as const) {
      await act(async () => storeQueueSpeedStat(stat));
      expect(hero.textContent).toContain(text);
    }
    await act(async () => storeQueueSpeedStat("off"));
  });

  it("scales audio per minute like a download rate", () => {
    expect(formatAudioPerMinute(0.5)).toBe("30 s");
    expect(formatAudioPerMinute(3)).toBe("3.0 min");
    expect(formatAudioPerMinute(26.1)).toBe("26 min");
    expect(formatAudioPerMinute(90)).toBe("1.5 h");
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

  it("says the disk is full, with or without books in the queue (#243)", async () => {
    const disk_full = { kind: "full" as const, message: "The disk is full: free some space for Kotoba to go on preparing audio.", free_bytes: 0 };
    setGen(gen([item({ fraction: 0.21 })], { disk_full }));
    await mount();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Disk full");
    expect(container.querySelector(".dl-hero-reason")!.textContent).toContain("The disk is full");
    setGen(gen([], { disk_full }));
    await rerender();
    expect(container.querySelector(".dl-disk-full")!.textContent).toContain("The disk is full");
    setGen(gen([]));
    await rerender();
    expect(container.querySelector(".dl-disk-full")).toBeNull();
  });

  it("says when the data folder can't be written to (#244)", async () => {
    const disk_full = { kind: "not_writable" as const, message: "Kotoba can't write to its data folder (/d): check the disk.", free_bytes: null };
    setGen(gen([item({ fraction: 0.4 })], { disk_full }));
    await mount();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Can't save");
    expect(container.querySelector(".dl-hero-reason")!.textContent).toContain("can't write to its data folder");
  });

  it("waits for a drive only when its own books are on it", async () => {
    const away = (doc_ids: string[]) => ({ kind: "not_writable" as const, message: "hdd isn't connected.", free_bytes: null, away: Object.fromEntries(doc_ids.map((d) => [d, `hdd of ${d} isn't connected.`])) });
    setGen(gen([item({ doc_id: "q", fraction: 0.4 })], { disk_full: away(["playing"]) }));
    await mount();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Preparing");
    setGen(gen([item({ doc_id: "q", fraction: 0.4 })], { disk_full: away(["playing", "q"]) }));
    await rerender();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Waiting");
    expect(container.querySelector(".dl-hero-reason")!.textContent).toContain("hdd of q isn't connected");
  });

  it("says a drive is full only of the books on it", async () => {
    const disk_full = { kind: "full" as const, message: "hdd is full.", free_bytes: 0, away: { f: "hdd is full." } };
    setGen(gen([item({ doc_id: "f" }), item({ doc_id: "q", state: "generating" })], { disk_full }));
    await mount();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Preparing");
    expect(container.querySelector('.dl-row[data-doc-id="f"]')!.textContent).toContain("Waits for its drive");
    setGen(gen([item({ doc_id: "f" })], { disk_full }));
    await rerender();
    expect(container.querySelector(".dl-hero-state")!.textContent).toBe("Disk full");
    expect(container.querySelector(".dl-hero-reason")!.textContent).toContain("hdd is full");
  });

  describe("dragging an Up next row", () => {
    const row = (id: string) => container.querySelector<HTMLElement>(`.dl-row[data-doc-id="${id}"]`)!;
    const order = () => [...container.querySelectorAll(".dl-row")].map((r) => r.getAttribute("data-doc-id"));
    const fire = (el: EventTarget, type: string, y: number) =>
      act(async () => void el.dispatchEvent(new MouseEvent(type, { bubbles: true, button: 0, clientY: y })));
    const place = () => container.querySelector<HTMLElement>(".dl-hero-place")!;
    const setup = async (more: Partial<GenerationState> = {}) => {
      setGen(gen(["g", "a", "b", "c"].map((id) => item({ doc_id: id, title: id.toUpperCase(), state: id === "g" ? "generating" : "queued" })), more));
      await mount();
      // jsdom has no layout: 80px rows from the top.
      ["a", "b", "c"].forEach((id, i) => {
        row(id).getBoundingClientRect = () => ({ top: i * 80, bottom: i * 80 + 80, height: 80, left: 0, right: 0, width: 0 }) as DOMRect;
      });
      // The banner above them.
      place().getBoundingClientRect = () => ({ top: -240, bottom: -40, height: 200, left: 0, right: 0, width: 0 }) as DOMRect;
    };

    it("up past the others sends the new order, shows it at once and doesn't open the book", async () => {
      await setup();
      let answer!: () => void;
      h.reorder.mockReturnValue(new Promise<void>((r) => (answer = r)));
      const title = row("c").querySelector(".ui-item-title button")!;
      await fire(title, "pointerdown", 200);
      await fire(window, "pointermove", 30);
      expect(row("c").hasAttribute("data-dragging")).toBe(true);
      // A browser sends the click right behind the pointerup, in one go.
      await act(async () => {
        window.dispatchEvent(new MouseEvent("pointerup", { clientY: 30 }));
        title.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      expect(h.reorder).toHaveBeenCalledWith(["g", "c", "a", "b"]);
      expect(order()).toEqual(["c", "a", "b"]);
      expect(onSelect).not.toHaveBeenCalled();
      await act(async () => answer());
    });

    it("onto the banner puts the book first, before the one being prepared", async () => {
      await setup();
      await fire(row("b"), "pointerdown", 100);
      await fire(window, "pointermove", 30);
      expect(place().hasAttribute("data-drop-here")).toBe(false);
      await fire(window, "pointermove", -140);
      expect(place().hasAttribute("data-drop-here")).toBe(true);
      await fire(window, "pointerup", -140);
      expect(h.prepareNow).toHaveBeenCalledWith("b");
      expect(h.reorder).not.toHaveBeenCalled();
    });

    it("not before a book that is listened to on the CPU, which is prepared alone", async () => {
      await setup({ playing_doc_id: "g", can_prepare_now: false });
      await fire(row("b"), "pointerdown", 100);
      await fire(window, "pointermove", -140);
      expect(place().hasAttribute("data-drop-here")).toBe(false);
      await fire(window, "pointerup", -140);
      expect(h.reorder).toHaveBeenCalledWith(["g", "b", "a", "c"]);
    });

    it("a refused order goes back and says why", async () => {
      await setup();
      h.reorder.mockRejectedValue(new Error("No connection"));
      await fire(row("a"), "pointerdown", 40);
      await fire(window, "pointermove", 130);
      await fire(window, "pointerup", 130);
      expect(h.reorder).toHaveBeenCalledWith(["g", "b", "a", "c"]);
      expect(order()).toEqual(["a", "b", "c"]);
      expect(row("a").textContent).toContain("No connection");
    });

    it("a still press, Escape, or a press on the menu moves nothing", async () => {
      await setup();
      await fire(row("b"), "pointerdown", 100);
      await fire(window, "pointermove", 102);
      await fire(window, "pointerup", 102);
      await fire(row("b"), "pointerdown", 100);
      await fire(window, "pointermove", 10);
      await act(async () => void window.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
      await fire(window, "pointerup", 10);
      await fire(row("b").querySelector(".dl-menu-button")!, "pointerdown", 100);
      await fire(window, "pointermove", 10);
      await fire(window, "pointerup", 10);
      expect(h.reorder).not.toHaveBeenCalled();
      expect(container.querySelector("[data-dragging]")).toBeNull();
    });
  });

  it("Prepare now puts a book before the one being prepared, which goes back to Up next", async () => {
    const books = (now: string) =>
      ["g", "a", "b"].map((id) => item({ doc_id: id, title: id.toUpperCase(), state: id === now ? "generating" : "queued" }));
    const now = (id: string) => container.querySelector<HTMLButtonElement>(`[aria-label="Prepare ${id} now"]`)!;
    setGen(gen(books("g"), { playing_doc_id: "g" }));
    await mount();
    await act(async () => now("B").click());
    expect(h.prepareNow).toHaveBeenCalledWith("b");
    setGen(gen(books("b"), { playing_doc_id: "g" }));
    await rerender();
    expect(container.querySelector(".dl-hero")!.getAttribute("data-doc-id")).toBe("b");
    expect(container.querySelector('.dl-row[data-doc-id="g"]')!.textContent).toContain("Listening, kept up to 15 min ahead");
    // On the CPU the book that is listened to is prepared alone.
    setGen(gen(books("g"), { playing_doc_id: "g", can_prepare_now: false }));
    await rerender();
    expect(now("B").disabled).toBe(true);
    expect(now("B").title).toContain("Pause it");
  });

  it("row menus follow the page when the book being prepared isn't first in the queue", async () => {
    setGen(gen(["a", "b", "g", "c"].map((id) => item({ doc_id: id, title: id.toUpperCase(), state: id === "g" ? "generating" : "queued" })), { playing_doc_id: "g" }));
    await mount();
    await openMenu("C");
    expect(menuItem("Prepare next").disabled).toBe(false);
    await act(async () => menuItem("Move up").click());
    expect(h.reorder).toHaveBeenLastCalledWith(["a", "c", "g", "b"]);
    await openMenu("B");
    await act(async () => menuItem("Move down").click());
    expect(h.reorder).toHaveBeenLastCalledWith(["a", "c", "g", "b"]);
    await openMenu("A");
    expect(menuItem("Move up").disabled).toBe(true);
  });

  it("Move up never puts a book before the one being prepared, also when another is above it in the queue", async () => {
    // X is passed over: its voice doesn't answer.
    setGen(gen(["x", "g", "b"].map((id) => item({ doc_id: id, title: id.toUpperCase(), state: id === "g" ? "generating" : "queued" }))));
    await mount();
    await openMenu("B");
    await act(async () => menuItem("Move up").click());
    expect(h.reorder).toHaveBeenLastCalledWith(["g", "b", "x"]);
  });

  it("Move up leaves the book being prepared where it is when no other gets before it", async () => {
    // F waits for "Prepare now": it stays first.
    setGen(gen(["f", "x", "a", "b"].map((id) => item({ doc_id: id, title: id.toUpperCase(), state: id === "x" ? "generating" : "queued" }))));
    await mount();
    await openMenu("B");
    await act(async () => menuItem("Move up").click());
    expect(h.reorder).toHaveBeenLastCalledWith(["f", "x", "b", "a"]);
  });

  it("reordering keeps a book that couldn't finish in its place, before the others", async () => {
    const state = { f: "failed", x: "queued", g: "generating", b: "queued" } as const;
    setGen(gen((["f", "x", "g", "b"] as const).map((id) => item({ doc_id: id, title: id.toUpperCase(), state: state[id] }))));
    await mount();
    await openMenu("B");
    await act(async () => menuItem("Move up").click());
    // Nor does B get before G, the one being prepared.
    expect(h.reorder).toHaveBeenLastCalledWith(["f", "g", "b", "x"]);
  });

  it("Move up leaves a book that was just paused in its place", async () => {
    setGen(gen(["a", "b", "g", "c"].map((id) => item({ doc_id: id, title: id.toUpperCase(), state: id === "g" ? "generating" : "queued" })), { playing_doc_id: null, listened_doc_id: "g" }));
    await mount();
    await openMenu("C");
    await act(async () => menuItem("Move up").click());
    expect(h.reorder).toHaveBeenLastCalledWith(["a", "c", "g", "b"]);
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

  describe("Couldn't finish", () => {
    const stuck = () =>
      item({ doc_id: "f1", title: "The Cauldron", position: 1, state: "failed", failed: 3, ready: 97, total: 100, fraction: 0.97, remaining: 3 });

    it("lists failed books in their own section after Up next, outside banner and lists", async () => {
      setGen(gen([item({ doc_id: "g1", title: "Active", position: 0, state: "generating", fraction: 0.5 }), stuck()]));
      await mount();
      expect(sections()).toEqual(["Up next 0", "Couldn't finish 1"]);
      expect(container.querySelector(".dl-hero")!.textContent).toContain("Active");
      expect(container.querySelector(".dl-hero")!.textContent).not.toContain("The Cauldron");
      const row = container.querySelector('[data-doc-id="f1"]')!;
      expect(row.closest('[aria-label="Couldn\'t finish"]')).not.toBeNull();
      expect(row.textContent).toContain("3 parts couldn't be prepared · 97% prepared");
      expect(container.querySelector(".dl-summary")!.textContent).toContain("1 in the queue");
    });

    it("never takes the banner when it is the only queued book, and is not the empty state", async () => {
      setGen(gen([stuck()]));
      await mount();
      expect(container.querySelector(".dl-hero")).toBeNull();
      expect(sections()).toEqual(["Couldn't finish 1"]);
      expect(container.textContent).not.toContain("Nothing in the queue");
    });

    it("Retry, Listen anyway and Remove from queue act on the book", async () => {
      setGen(gen([stuck()]));
      await mount();
      const row = container.querySelector<HTMLElement>('[data-doc-id="f1"]')!;
      const inRow = (t: string) => [...row.querySelectorAll("button")].find((b) => b.textContent === t)!;
      await act(async () => inRow("Retry").click());
      expect(h.retry).toHaveBeenCalledWith("f1");
      await act(async () => inRow("Listen anyway").click());
      expect(onSelect).toHaveBeenCalledWith("f1");
      await openMenu("The Cauldron");
      await act(async () => menuItem("Remove from queue").click());
      expect(h.dequeue).toHaveBeenCalledWith("f1");
    });

    it("Details opens the failed-parts dialog and Escape closes it", async () => {
      setGen(gen([stuck()]));
      await mount();
      await act(async () => btn("Details").click());
      const dialog = document.querySelector('[role="dialog"]')!;
      expect(dialog.textContent).toContain("Chapter 2, part 7");
      expect(dialog.textContent).toContain("RuntimeError: boom");
      expect(dialog.textContent).toContain("5 attempts");
      await act(async () => {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
      });
      expect(document.querySelector('[role="dialog"]')).toBeNull();
    });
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
    expect([...container.querySelectorAll(".dl-row .ui-item-title button")].map((e) => e.textContent)).toEqual(["New", "Old"]);
    expect(container.querySelector(".dl-prepared")!.textContent).toMatch(/^Prepared today \d\d:\d\d$/);
    expect(btn("Listen")).toBeUndefined(); // the book itself opens it
    await act(async () => btn("New").click());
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
