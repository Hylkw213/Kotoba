import type { EnginePool } from "../api/types";
import { formatMemory } from "../lib/format";

/** The hard cap on engines (and so on the "Engines per book" setting). */
export const MAX_ENGINES = 24;

/** Parses the "Engines per book" field: empty = automatic (`null`), a
 * whole number 1-24 = always that many, anything else = `"invalid"`. */
export function parseParallel(text: string): number | null | "invalid" {
  const t = text.trim();
  if (t === "") return null;
  if (!/^\d+$/.test(t)) return "invalid";
  const n = Number(t);
  return n >= 1 && n <= MAX_ENGINES ? n : "invalid";
}

export function engines(n: number): string {
  return n === 1 ? "1 engine" : `${n} engines`;
}

/** The program the pool is making room for ("another program" unnamed). */
export function busyName(pool: EnginePool): string {
  return pool.busy_with || "another program";
}

/** With a set "Engines per book": a warning when that many won't fit in
 * the computer's memory (RAM), else "". Each engine on the graphics card
 * holds more RAM than video memory (#247). */
export function ramWarning(pool: EnginePool): string {
  const n = pool.limit_setting;
  const fits = pool.ram_fits;
  if (pool.reason !== "fixed" || !n || fits == null || n <= fits) return "";
  const each = pool.ram_per_engine_mb ? `, each needs about ${formatMemory(pool.ram_per_engine_mb)}` : "";
  return ` · only ${fits} fit in memory (RAM)${each}`;
}

/** The live status line under "Engines per book". */
export function poolStatusLine(pool: EnginePool | null): string {
  if (!pool) return "";
  if (pool.reason === "fixed") {
    // `desired` is the set number while a book is waiting, else 1.
    const n = pool.desired;
    const now = pool.running < n ? `Now: ${engines(pool.running)} · starting ${n}` : `Now: ${engines(pool.running)}`;
    return now + ramWarning(pool);
  }
  if (!pool.auto_available) {
    if (pool.reason === "cpu") return "1 engine on this computer";
    if (pool.reason === "busy") return `1 engine while ${busyName(pool)} uses the graphics card`;
    return "1 engine";
  }
  if (pool.running > 1) {
    const vram = pool.per_engine_mb ? ` · ${formatMemory(pool.running * pool.per_engine_mb)} of video memory` : "";
    const enough =
      pool.reason === "saturated"
        ? " · more wouldn't be faster"
        : pool.reason === "low_ram"
          ? " · more won't fit in memory (RAM)"
          : pool.reason === "low_vram"
            ? " · more won't fit in video memory"
            : "";
    return `Now: ${engines(pool.running)}${vram}${enough}`;
  }
  if (pool.reason === "low_vram") return "1 engine — not enough free video memory";
  if (pool.reason === "low_ram") return "1 engine — not enough free memory (RAM) for another";
  return "Now: 1 engine";
}
