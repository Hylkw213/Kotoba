import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Stats } from "../api/types";
import { StatsTab } from "./StatsTab";

const h = vi.hoisted(() => ({ getStats: vi.fn(), clear: vi.fn() }));

vi.mock("../api/client", () => ({
  getStats: (from: string, to: string) => h.getStats(from, to),
  clearListeningHistory: () => h.clear(),
  docCoverUrl: (id: string) => `/api/docs/${id}/cover`,
}));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: () => ({ close: () => undefined }),
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (sel: (s: unknown) => unknown) => sel({ documents: [{ id: "d1", has_cover: false }] }),
}));

function stats(over: Partial<Stats> = {}): Stats {
  const days = Array.from({ length: 7 }, (_, i) => ({
    date: `2026-11-${String(23 + i).padStart(2, "0")}`,
    listened_s: i === 6 ? 3600 : i === 5 ? 1800 : 0,
    content_s: i === 6 ? 5400 : i === 5 ? 1800 : 0,
  }));
  return {
    from_date: "2026-11-23",
    to_date: "2026-11-29",
    days,
    books: [{ document_id: "d1", title: "Moby Dick", listened_s: 5400, content_s: 7200, sessions: 3, last_listened_at: "x" }],
    total_listened_s: 5400,
    total_content_s: 7200,
    finished: [],
    finished_this_year: 4,
    streak_days: 2,
    ...over,
  };
}

describe("StatsTab", () => {
  let root: Root;
  let container: HTMLDivElement;
  const onSelect = vi.fn();
  const mount = async () => {
    await act(async () => root.render(<StatsTab onSelect={onSelect} />));
  };
  const btn = (text: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === text)!;

  beforeEach(() => {
    h.getStats.mockReset().mockResolvedValue(stats());
    h.clear.mockReset().mockResolvedValue(undefined);
    onSelect.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("keeps the chosen period when the answer for the other one comes late", async () => {
    let late!: (s: Stats) => void;
    h.getStats.mockReset().mockResolvedValueOnce(stats()).mockReturnValueOnce(new Promise((r) => (late = r)));
    await mount();
    const choose = (label: string) =>
      act(async () => [...container.querySelectorAll<HTMLElement>(".stats-period *")].find((el) => el.textContent === label)!.click());
    await choose("Last 30 days");
    h.getStats.mockResolvedValue(stats({ finished_this_year: 7 }));
    await choose("Last 7 days");
    await act(async () => late(stats({ finished_this_year: 99 })));
    expect(container.textContent).toContain("7 books");
    expect(container.textContent).not.toContain("99 books");
  });

  it("shows totals, streak, finished this year, the chart and the per-book list", async () => {
    await mount();
    const t = container.textContent!;
    expect(t).toContain("1 h 30 min");
    expect(t).toContain("2 h of book"); // 7200 s of content
    expect(t).toContain("2 days");
    expect(t).toContain("4 books");
    expect(t).toContain("Moby Dick");
    expect(t).toContain("3 sessions");
    expect(container.querySelectorAll("rect.stats-bar")).toHaveLength(7);
    expect(container.querySelectorAll("rect.stats-bar-empty")).toHaveLength(5);
    expect(container.querySelector("svg")!.getAttribute("aria-label")).toMatch(/Busiest day/);
    expect(container.querySelectorAll("table tbody tr")).toHaveLength(7);
    await act(async () => btn("Moby Dick").click());
    expect(onSelect).toHaveBeenCalledWith("d1");
  });

  it("switches period and refetches", async () => {
    await mount();
    expect(h.getStats).toHaveBeenCalledTimes(1);
    const option = [...container.querySelectorAll<HTMLLabelElement>(".stats-period label")].find(
      (l) => l.textContent === "Last 30 days",
    )!;
    await act(async () => option.querySelector("input")!.click());
    expect(h.getStats).toHaveBeenCalledTimes(2);
    const [from, to] = h.getStats.mock.calls[1];
    expect((new Date(to).getTime() - new Date(from).getTime()) / 86_400_000).toBe(29);
  });

  it("shows an empty state", async () => {
    h.getStats.mockResolvedValue(stats({ total_listened_s: 0, total_content_s: 0, books: [] }));
    await mount();
    expect(container.textContent).toContain("Nothing listened to in this period yet");
    expect(container.querySelector(".stats-chart")).toBeNull();
  });

  it("clears the history only after a confirmation", async () => {
    await mount();
    await act(async () => btn("Clear listening history").click());
    expect(h.clear).not.toHaveBeenCalled();
    await act(async () => btn("Cancel").click());
    expect(btn("Clear listening history")).toBeTruthy();
    await act(async () => btn("Clear listening history").click());
    await act(async () => btn("Clear").click());
    expect(h.clear).toHaveBeenCalledTimes(1);
    expect(h.getStats).toHaveBeenCalledTimes(2); // refetched
  });
});
