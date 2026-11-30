import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GenerationItem, GenerationState, StorageAudio, StorageDoc } from "../api/types";
import { DownloadsTab, expiryLabel, formatBytes, formatEta } from "./DownloadsTab";

const h = vi.hoisted(() => ({
  getStorageAudio: vi.fn(),
  deleteDocAudio: vi.fn(),
  enqueueBatch: vi.fn(),
  dequeue: vi.fn(),
  reorder: vi.fn(),
  setPaused: vi.fn(),
  handlers: {} as Record<string, () => void>,
  state: {} as Record<string, unknown>,
}));

vi.mock("../api/client", () => ({
  getStorageAudio: () => h.getStorageAudio(),
  deleteDocAudio: (id: string) => h.deleteDocAudio(id),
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
function doc(over: Partial<StorageDoc>): StorageDoc {
  return {
    doc_id: "d1",
    title: "Moby Dick",
    total_bytes: 13_000_000,
    audio_bytes: 13_000_000,
    exports_bytes: 0,
    last_used_at: null,
    expires_at: null,
    downloaded: true,
    voices: [{ engine_id: "kokoro", voice_id: "af_heart", chunks_ready: 400, chunks_total: 400, bytes: 13_000_000 }],
    exports: [],
    ...over,
  };
}
function payload(docs: StorageDoc[] = [doc({})], over: Partial<StorageAudio> = {}): StorageAudio {
  return { total_bytes: 2_400_000_000, keep_synthesized_audio: false, audio_retention_days: 7, docs, ...over };
}

describe("DownloadsTab", () => {
  let root: Root;
  let container: HTMLDivElement;
  const onSelect = vi.fn();
  const onChooseBooks = vi.fn();

  const setGen = (g: GenerationState | null) => {
    h.state.generation = g;
  };
  const mount = async () => {
    await act(async () =>
      root.render(<DownloadsTab currentDocId={null} onSelect={onSelect} onChooseBooks={onChooseBooks} />),
    );
  };
  const rerender = mount;
  const btn = (text: string) =>
    [...container.querySelectorAll("button")].find((b) => b.textContent === text)!;
  const menuItem = (text: string) =>
    [...container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')].find((b) => b.textContent === text)!;
  const openMenu = async (title: string) =>
    act(async () => container.querySelector<HTMLButtonElement>(`[aria-label="More actions for ${title}"]`)!.click());
  const sections = () => [...container.querySelectorAll(".dl-section-title")].map((e) => e.textContent);

  beforeEach(() => {
    h.getStorageAudio.mockReset().mockResolvedValue(payload());
    for (const f of [h.deleteDocAudio, h.enqueueBatch, h.dequeue, h.reorder, h.setPaused]) {
      f.mockReset().mockResolvedValue(undefined);
    }
    h.state = {
      engines: [{ id: "kokoro", voices: [{ id: "af_heart", name: "Heart" }] }],
      documents: [
        { id: "d1", has_cover: true, author: "Melville" },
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
      h.getStorageAudio.mockResolvedValue(payload([]));
      setGen(gen([]));
      await mount();
      expect(container.textContent).toContain("No downloads yet");
      expect(container.textContent).toContain(
        "Download books to listen without waiting, or to send them to your phone.",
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

  it("lists Downloading (active first, then waiting with position) and Downloaded", async () => {
    setGen(
      gen([
        item({ doc_id: "w1", title: "Waiting A", position: 0 }),
        item({ doc_id: "g1", title: "Active", position: 1, state: "generating", fraction: 0.38, eta_s: 720 }),
        item({ doc_id: "w2", title: "Waiting B", position: 2 }),
      ]),
    );
    await mount();
    expect(sections()).toEqual(["Downloading 3", "Downloaded 1"]);
    const rows = [...container.querySelectorAll(".dl-row")].map((r) => r.querySelector(".dl-title")!.textContent);
    expect(rows).toEqual(["Active", "Waiting A", "Waiting B", "Moby Dick"]);
    const t = container.textContent!;
    expect(t).toContain("38% · 12 min left");
    expect(t).toContain("Waiting · #1");
    expect(t).toContain("Waiting · #3");
    expect(t).toContain("Downloaded · 12 MB · Heart");
    expect(t).toContain("Melville");
    const bar = container.querySelector("progress")!;
    expect(bar.getAttribute("aria-valuetext")).toBe("38 percent, 12 min left");
    expect(container.querySelector(".dl-summary")!.textContent).toBe(
      "1 downloading · 2 waiting · 2.2 GB on this computer",
    );
    expect(container.querySelector('[title="Waiting A"]')).toBeTruthy();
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

  it("queued row menu: download next, move up/down, cancel", async () => {
    setGen(gen([item({ doc_id: "a", title: "A" }), item({ doc_id: "b", title: "B" }), item({ doc_id: "c", title: "C" })]));
    await mount();
    await openMenu("B");
    expect(menuItem("Move up").disabled).toBe(false);
    await act(async () => menuItem("Download next").click());
    expect(h.enqueueBatch).toHaveBeenCalledWith(["b"], 0);
    await openMenu("B");
    await act(async () => menuItem("Move up").click());
    expect(h.reorder).toHaveBeenCalledWith(["b", "a", "c"]);
    await openMenu("B");
    await act(async () => menuItem("Move down").click());
    expect(h.reorder).toHaveBeenCalledWith(["a", "c", "b"]);
    await openMenu("B");
    await act(async () => menuItem("Cancel download").click());
    expect(h.dequeue).toHaveBeenCalledWith("b");
    // first row can't move up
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

  it("downloaded row: open book, and Remove download confirms inline", async () => {
    setGen(gen([]));
    await mount();
    await openMenu("Moby Dick");
    await act(async () => menuItem("Open book").click());
    expect(onSelect).toHaveBeenCalledWith("d1");
    await openMenu("Moby Dick");
    await act(async () => menuItem("Remove download").click());
    expect(h.deleteDocAudio).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Remove download?");
    await act(async () => menuItem("Cancel").click());
    expect(h.deleteDocAudio).not.toHaveBeenCalled();
    await act(async () => menuItem("Remove download").click());
    h.getStorageAudio.mockResolvedValue(payload([]));
    await act(async () => menuItem("Remove").click());
    expect(h.deleteDocAudio).toHaveBeenCalledWith("d1");
    expect(container.textContent).toContain("No downloads yet");
  });

  it("shows 'Stop playback first' on 409", async () => {
    h.deleteDocAudio.mockRejectedValue(Object.assign(new Error("conflict"), { status: 409 }));
    setGen(gen([]));
    await mount();
    await openMenu("Moby Dick");
    await act(async () => menuItem("Remove download").click());
    await act(async () => menuItem("Remove").click());
    expect(container.textContent).toContain("Stop playback first");
  });

  it("Played recently: cached audio with expiry and a Download action", async () => {
    h.getStorageAudio.mockResolvedValue(
      payload([
        doc({
          doc_id: "r1",
          title: "Cached",
          downloaded: false,
          audio_bytes: 3_000_000,
          expires_at: new Date(Date.now() + 4 * 86_400_000 - 60_000).toISOString(),
        }),
      ]),
    );
    setGen(gen([]));
    await mount();
    expect(sections()).toEqual(["Played recently 1"]);
    expect(container.textContent).toContain("Removed in 4 days · 2.9 MB");
    expect(container.textContent).toContain("No downloads yet");
    await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="Download Cached"]')!.click());
    expect(h.enqueueBatch).toHaveBeenCalledWith(["r1"], null);
  });

  it("puts failed items under Needs attention", async () => {
    setGen(gen([item({ doc_id: "f", title: "Broken", failed: 2 })]));
    await mount();
    expect(sections()).toEqual(["Needs attention 1", "Downloaded 1"]);
    expect(container.textContent).toContain("2 sections couldn't be made");
  });

  it("announces a finished download politely", async () => {
    setGen(gen([item({ doc_id: "a", title: "Dune", state: "generating" })]));
    await mount();
    setGen(gen([]));
    await rerender();
    expect(container.querySelector('[role="status"]')!.textContent).toBe("Download finished: Dune");
  });

  it("does not announce a cancelled download", async () => {
    setGen(gen([item({ doc_id: "a", title: "Dune" })]));
    await mount();
    await openMenu("Dune");
    await act(async () => menuItem("Cancel download").click());
    setGen(gen([]));
    await rerender();
    expect(container.querySelector('[role="status"]')!.textContent).toBe("");
  });

  it("refreshes storage every ~3s while downloading, and on storage.changed", async () => {
    vi.useFakeTimers();
    try {
      setGen(gen([item({ state: "generating", fraction: 0.1 })]));
      await mount();
      expect(h.getStorageAudio).toHaveBeenCalledTimes(1);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3200);
      });
      expect(h.getStorageAudio).toHaveBeenCalledTimes(2);
      await act(async () => {
        h.handlers["storage.changed"]();
        h.handlers["storage.changed"]();
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(h.getStorageAudio.mock.calls.length).toBeGreaterThanOrEqual(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it("formats sizes, eta and expiry", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatEta(20)).toBe("less than a minute left");
    expect(formatEta(65 * 60)).toBe("1 h 5 min left");
    expect(formatEta(null)).toBeNull();
    const d = doc({ expires_at: new Date(Date.now() - 1000).toISOString() });
    expect(expiryLabel(d, false)).toBe("Removed soon");
    expect(expiryLabel(doc({ expires_at: null }), false)).toBe("");
    expect(expiryLabel(d, true)).toBe("Kept on this computer");
  });

  it("explains balanced mode and switches to Full on request", async () => {
    setGen(gen([item({})], { gpu_mode: "balanced" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).toContain("Downloads only run in Full GPU mode.");
    await act(async () => btn("Use Full mode").click());
    expect(h.state.saveSettings).toHaveBeenCalledWith({ gpu_mode: "full" });
    expect(h.state.refreshGeneration).toHaveBeenCalled();
  });

  it("shows no balanced-mode notice in full mode, when empty, or when paused", async () => {
    setGen(gen([item({})], { gpu_mode: "full" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain("Downloads only run in Full GPU mode");
    setGen(gen([], { gpu_mode: "balanced" } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain("Downloads only run in Full GPU mode");
    setGen(gen([item({})], { gpu_mode: "balanced", paused: true } as Partial<GenerationState>));
    await mount();
    expect(container.textContent).not.toContain("Downloads only run in Full GPU mode");
  });
});
