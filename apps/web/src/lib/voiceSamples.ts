/** The voice samples shipped with the app (ADR 0038): one short clip per
 * voice of every voice model, in `public/voice-samples/<engine>/<voice>.opus`,
 * and `index.json` listing every model's voices. Lets the Prepare dialog
 * list and play any voice before its model is downloaded (a model that
 * isn't running can't list its own voices). Made by
 * `scripts/make-voice-samples.py`. */
import type { Engine } from "../api/types";
import { sameLanguage, voiceLanguage } from "./language";

export type Voice = Engine["voices"][number];
export type SampleIndex = Record<string, Voice[]>;

const BASE = `${import.meta.env.BASE_URL}voice-samples/`;

let indexPromise: Promise<SampleIndex> | null = null;

/** The index, fetched once per app session (an empty one if it can't be
 * read: the dialog then lists running engines' voices only). */
export function loadSampleIndex(fetchFn: typeof fetch = fetch): Promise<SampleIndex> {
  if (!indexPromise) {
    indexPromise = fetchFn(`${BASE}index.json`)
      .then((r) => (r.ok ? (r.json() as Promise<SampleIndex>) : {}))
      .catch(() => ({}));
  }
  return indexPromise;
}

/** For tests. */
export function resetSampleIndex(): void {
  indexPromise = null;
}

/** The shipped sample of one voice, or null when there is none (a mix or
 * an upload of the user's own). */
export function sampleUrlFor(index: SampleIndex, engineId: string, voiceId: string): string | null {
  return index[engineId]?.some((v) => v.id === voiceId)
    ? `${BASE}${engineId}/${encodeURIComponent(voiceId)}.opus`
    : null;
}

/** A model's voices that can read a book in `language` (all of them when it
 * is unknown): every voice in the shipped index, in its order, then any
 * the running engine has that the index doesn't (the user's own mixes).
 * The running engine's entry wins for a voice both have. */
export function modelVoices(
  engine: Engine | undefined,
  index: SampleIndex,
  engineId: string,
  language: string | null,
): Voice[] {
  const own = (engine?.voices ?? []).filter((v) => v.installed !== false || !v.blend);
  const byId = new Map(own.map((v) => [v.id, v]));
  const shipped = index[engineId] ?? [];
  const shippedIds = new Set(shipped.map((v) => v.id));
  const all = [...shipped.map((v) => byId.get(v.id) ?? v), ...own.filter((v) => !shippedIds.has(v.id))];
  return language ? all.filter((v) => sameLanguage(voiceLanguage(v), language)) : all;
}
