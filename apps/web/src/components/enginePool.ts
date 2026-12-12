import type { EnginePool } from "../api/types";

/** The hard cap on engines (and so on the "Engines per book" setting). */
export const MAX_ENGINES = 24;

/** Parses the "Engines per book" field: empty = no limit (`null`), a
 * whole number 1-24 = that limit, anything else = `"invalid"`. */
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

/** The live status line under "Engines per book". */
export function poolStatusLine(pool: EnginePool | null): string {
  if (!pool) return "";
  if (!pool.auto_available) {
    if (pool.reason === "cpu") return "1 engine on this computer";
    if (pool.reason === "busy") return `1 engine while ${busyName(pool)} uses the graphics card`;
    return "1 engine";
  }
  if (pool.running > 1) {
    const gb = pool.per_engine_mb ? ` · ${((pool.running * pool.per_engine_mb) / 1024).toFixed(1)} GB of video memory` : "";
    const enough = pool.reason === "saturated" ? " · more wouldn't be faster" : "";
    return `Now: ${engines(pool.running)}${gb}${enough}`;
  }
  if (pool.reason === "low_vram") return "1 engine — not enough free video memory";
  return "Now: 1 engine";
}
