/** Pure helpers for rendering an engine's live availability — shared by
 * `EngineVoicePicker` (engine cards) and `StatusBanner` (the load/download
 * strip). Kept framework-free so they're plain-function Vitest targets.
 */

import type { Engine, EngineAvailability } from "../api/types";
import type { StatusTone } from "../ui";

export const AVAILABILITY_LABEL: Record<EngineAvailability, string> = {
  unreachable: "Unreachable",
  idle: "Idle",
  loading: "Loading",
  ready: "Ready",
  error: "Error",
};

const TONE: Record<EngineAvailability, StatusTone> = {
  unreachable: "error",
  idle: "busy",
  loading: "busy",
  ready: "ok",
  error: "error",
};

/** The colour of an engine's <StatusDot>. */
export function availabilityTone(availability: EngineAvailability): StatusTone {
  return TONE[availability];
}

/** A short human reason string for the engine's current availability, or
 * `null` when there's nothing worth surfacing (e.g. plain `ready`/`idle`).
 * `loading` renders the `/health` `progress` field the plan calls for,
 * e.g. "downloading 45%". */
export function availabilityReason(engine: Engine): string | null {
  // Checked first and independent of `availability`: the VRAM governor
  // refuses admission WITHOUT ever calling the engine's own `/load` (see
  // `EngineManager._vram_admit` in the API), so a VRAM-blocked engine's
  // `availability` stays whatever it already was (almost always "idle")
  // — this is the only signal that it's actually waiting on something.
  if (engine.waiting_for_vram) {
    return engine.waiting_for_vram;
  }
  if (engine.availability === "unreachable") {
    return engine.error ?? "container not reachable";
  }
  if (engine.availability === "error") {
    return engine.error ?? "failed to load";
  }
  if (engine.availability === "loading") {
    if (!engine.progress) return "loading…";
    const pct = engine.progress.pct != null ? ` ${engine.progress.pct.toFixed(0)}%` : "";
    return `${engine.progress.stage}${pct}`;
  }
  return null;
}

/** Whether an engine can be selected in the picker at all — unreachable
 * engines are greyed out and unselectable per the plan. */
export function isEngineSelectable(engine: Engine): boolean {
  return engine.availability !== "unreachable";
}

/** A short GPU-sharing hint for an engine card (the plan's "coresident/
 * VRAM hint") — actual VRAM figures come only from `vram_used_mb` (only
 * meaningful once loaded); otherwise this just states the arbitration
 * behavior so users understand why picking a non-coresident engine can
 * take a while and evict whatever else was loaded. */
export function gpuHint(engine: Engine): string {
  return engine.coresident
    ? "Shares the GPU with other engines (fast switch)"
    : "Uses the whole GPU (switching unloads other engines)";
}

/** `engine.status`'s SSE payload for load/download progress banners — a
 * short "Loading X… downloading 45%" style label, or `null` if the engine
 * isn't in a state worth bannering (ready/idle engines disappear from the
 * banner entirely). */
export function loadingBannerLabel(engine: Engine): string | null {
  if (engine.waiting_for_vram) {
    return `${engine.display_name}: ${engine.waiting_for_vram}`;
  }
  if (engine.availability === "loading") {
    const reason = availabilityReason(engine);
    return `Loading ${engine.display_name}…${reason ? ` ${reason}` : ""}`;
  }
  if (engine.availability === "error") {
    return `${engine.display_name} failed to load${engine.error ? `: ${engine.error}` : ""}`;
  }
  if (engine.availability === "unreachable") {
    return `${engine.display_name} is unreachable`;
  }
  return null;
}

/** Full `title`-tooltip text for an engine's current status: the display
 * name plus the short `availabilityReason`, with the raw underlying
 * `error_detail` (e.g. the literal `[Errno -3] Temporary failure in name
 * resolution` behind a friendly "engine not reachable" reason) appended in
 * parens when the engine surfaced one distinct from the short reason
 * itself — never shown inline, only in a `title` attribute. */
export function detailedReason(engine: Engine): string {
  const reason = availabilityReason(engine);
  if (!reason) return engine.display_name;
  const detail =
    engine.error_detail && engine.error_detail !== reason ? ` (${engine.error_detail})` : "";
  return `${engine.display_name} — ${reason}${detail}`;
}

/** Engines worth showing in the (auto-disappearing) `StatusBanner` — only
 * ones actively loading, erroring, or unreachable; `ready`/`idle` engines
 * are unremarkable and belong in the picker, not a persistent banner. */
export function notableEngines(engines: Engine[]): Engine[] {
  return engines.filter(
    (e) =>
      (e.availability === "loading" && !e.ahead) ||
      e.availability === "error" ||
      e.availability === "unreachable" ||
      Boolean(e.waiting_for_vram),
  );
}

/** `notableEngines`, further scoped to the current document's OWN active
 * engine (`doc.engine_id`) — other engines' loading/error/unreachable
 * state already has a home (the `EngineVoicePicker` cards), so it must not
 * also flood the global `StatusBanner` on every page view. This matters
 * concretely: an engine can be permanently stuck `error` (e.g. a model
 * this install can't download) with a traceback-sized `error` string, and
 * that has nothing to do with a document that's happily playing on Kokoro. Returns `[]`
 * when no document is open or its active engine isn't in a notable state. */
export function bannerEngines(engines: Engine[], activeEngineId: string | null): Engine[] {
  if (!activeEngineId) return [];
  return notableEngines(engines).filter((e) => e.id === activeEngineId);
}

/** The first line of `reason`, capped at `maxChars` — inline UI (banner
 * strip, engine card) should never render a raw multi-line error/traceback
 * (e.g. a gated-HF-repo 401 response body) in full; the caller is expected
 * to put the untruncated `reason` in a `title` tooltip alongside this. */
export function shortReason(reason: string, maxChars = 100): string {
  const firstLine = reason.split("\n")[0].trim();
  return firstLine.length > maxChars ? `${firstLine.slice(0, maxChars - 1)}…` : firstLine;
}
