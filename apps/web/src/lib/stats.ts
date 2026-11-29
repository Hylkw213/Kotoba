/** Pure helpers for the Stats page (`components/StatsTab.tsx`). */

import type { StatsDay } from "../api/types";

export type StatsPeriod = "week" | "month";

export const PERIOD_DAYS: Record<StatsPeriod, number> = { week: 7, month: 30 };

/** "2026-11-29" for a local date (not UTC: days are the user's days). */
export function localYmd(d: Date): string {
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${mm}-${dd}`;
}

/** The inclusive local-day range for a period ending today: the last 7 or 30
 * days (today included). */
export function periodRange(period: StatsPeriod, now: Date = new Date()): { from: string; to: string } {
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - (PERIOD_DAYS[period] - 1));
  return { from: localYmd(start), to: localYmd(now) };
}

/** "0 min", "<1 min", "42 min", "1 h", "2 h 05 min". */
export function formatDuration(seconds: number): string {
  if (!(seconds > 0)) return "0 min";
  if (seconds < 60) return "<1 min";
  const totalMin = Math.round(seconds / 60);
  if (totalMin < 60) return `${totalMin} min`;
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  return m === 0 ? `${h} h` : `${h} h ${String(m).padStart(2, "0")} min`;
}

/** Local date from "YYYY-MM-DD" without the UTC shift `new Date(str)` has. */
export function parseYmd(ymd: string): Date {
  const [y, m, d] = ymd.split("-").map(Number);
  return new Date(y, m - 1, d);
}

export function dayLabel(ymd: string, style: "short" | "long" = "short"): string {
  const d = parseYmd(ymd);
  return style === "short"
    ? d.toLocaleDateString(undefined, { weekday: "short" })
    : d.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric" });
}

/** Which days get an x-axis label: every day for a week, every 5th (and the
 * last) for a month, so labels never collide. */
export function labelledDays(days: StatsDay[]): Set<number> {
  const out = new Set<number>();
  if (days.length <= 7) {
    days.forEach((_, i) => out.add(i));
    return out;
  }
  for (let i = days.length - 1; i >= 0; i -= 5) out.add(i);
  return out;
}

export interface BarGeometry {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** Bars for a `width` x `height` plot: equal slots, 2px stub for an empty
 * day (so the axis reads as "nothing" rather than a gap), scaled to the
 * busiest day. */
export function barGeometry(days: StatsDay[], width: number, height: number): BarGeometry[] {
  const max = Math.max(0, ...days.map((d) => d.listened_s));
  const slot = width / Math.max(days.length, 1);
  const w = Math.max(2, slot * 0.64);
  return days.map((d, i) => {
    const h = max > 0 && d.listened_s > 0 ? Math.max(2, (d.listened_s / max) * height) : 2;
    return { x: i * slot + (slot - w) / 2, y: height - h, w, h };
  });
}

/** The text alternative of the chart, e.g. "Listening per day. Busiest: ...". */
export function chartSummary(days: StatsDay[]): string {
  const total = days.reduce((a, d) => a + d.listened_s, 0);
  if (total <= 0) return "Listening per day: no listening in this period.";
  const best = days.reduce((a, d) => (d.listened_s > a.listened_s ? d : a), days[0]);
  return `Listening per day, ${days.length} days, ${formatDuration(total)} in total. Busiest day: ${dayLabel(best.date, "long")}, ${formatDuration(best.listened_s)}.`;
}
