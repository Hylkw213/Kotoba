import { describe, expect, it } from "vitest";
import type { StatsDay } from "../api/types";
import { barGeometry, chartSummary, labelledDays, localYmd, periodRange } from "./stats";

const day = (date: string, listened_s: number): StatsDay => ({ date, listened_s, content_s: listened_s });

describe("stats helpers", () => {
  it("builds inclusive local-day ranges ending today", () => {
    const now = new Date(2026, 11, 2, 23, 30); // 2 Dec 2026, late evening
    expect(periodRange("week", now)).toEqual({ from: "2026-11-26", to: "2026-12-02" });
    expect(periodRange("month", now)).toEqual({ from: "2026-11-03", to: "2026-12-02" });
    expect(localYmd(new Date(2026, 0, 5))).toBe("2026-01-05");
  });

  it("scales bars to the busiest day with a stub for empty days", () => {
    const bars = barGeometry([day("a", 0), day("b", 50), day("c", 100)], 300, 100);
    expect(bars.map((b) => b.h)).toEqual([2, 50, 100]);
    expect(bars[2].y).toBe(0);
    expect(bars[0].x).toBeGreaterThan(0);
    expect(barGeometry([day("a", 0)], 100, 50)[0].h).toBe(2);
  });

  it("labels every day in a week, every fifth in a month, always the last", () => {
    expect(labelledDays(Array.from({ length: 7 }, (_, i) => day(String(i), 0))).size).toBe(7);
    const month = labelledDays(Array.from({ length: 30 }, (_, i) => day(String(i), 0)));
    expect(month.has(29)).toBe(true);
    expect(month.has(28)).toBe(false);
    expect(month.has(24)).toBe(true);
  });

  it("summarises the chart for screen readers", () => {
    expect(chartSummary([day("2026-11-01", 0), day("2026-11-02", 0)])).toMatch(/no listening/);
    const s = chartSummary([day("2026-11-01", 600), day("2026-11-02", 1800)]);
    expect(s).toMatch(/2 days/);
    expect(s).toMatch(/40 min in total/);
    expect(s).toMatch(/30 min/);
  });
});
