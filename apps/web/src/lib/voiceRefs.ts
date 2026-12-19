/** Looks up a voice by engine + voice id across every voice model, also
 * when its model is off or the voice isn't installed (the picker's
 * favourites and "already prepared" lists). */
import { enginePreviewUrl } from "../api/client";
import type { Engine, VoiceModel, VoiceRef } from "../api/types";
import { isEngineSelectable } from "../components/engineAvailability";
import { isAvailable } from "./voiceModels";
import { sampleUrlFor, type SampleIndex, type Voice } from "./voiceSamples";

/** What can be done with the voice right now: use it, download it, turn its
 * model on, wait for its model, or nothing. */
export type VoiceRefState = "ready" | "download" | "model-off" | "waiting" | "unavailable";

export interface ResolvedVoice {
  engineId: string;
  voice: Voice;
  modelName: string;
  model: VoiceModel | undefined;
  state: VoiceRefState;
}

export function resolveVoiceRef(
  ref: VoiceRef,
  engines: Engine[],
  models: VoiceModel[],
  index: SampleIndex,
): ResolvedVoice {
  const engine = engines.find((e) => e.id === ref.engine_id);
  const model = models.find((m) => m.id === ref.engine_id);
  const own = engine?.voices.find((v) => v.id === ref.voice_id);
  const voice = own ??
    index[ref.engine_id]?.find((v) => v.id === ref.voice_id) ?? { id: ref.voice_id, name: ref.voice_id };
  let state: VoiceRefState;
  if (model && !isAvailable(model)) state = "unavailable";
  else if (model && !model.enabled) state = "model-off";
  else if (!engine) state = "unavailable";
  else if (!isEngineSelectable(engine) || engine.voices.length === 0) state = "waiting";
  else if (!own) state = "unavailable";
  else if (own.installed !== false) state = "ready";
  else state = engine.supports_voice_management ? "download" : "unavailable";
  return {
    engineId: ref.engine_id,
    voice,
    modelName: model?.display_name ?? engine?.display_name ?? ref.engine_id,
    model,
    state,
  };
}

/** Where a sample of the voice can be played from, best first; empty when
 * there is none. An installed voice is heard from its engine, so the sample
 * is made by what will read the book; the clip shipped with the app covers
 * every other case, offline too. */
export function previewUrls(
  engineId: string,
  voice: Voice,
  engines: Engine[],
  index: SampleIndex,
): string[] {
  const engine = engines.find((e) => e.id === engineId);
  const shipped = sampleUrlFor(index, engineId, voice.id);
  const installed =
    !!engine && isEngineSelectable(engine) && engine.voices.some((v) => v.id === voice.id && v.installed !== false);
  const live = installed ? enginePreviewUrl(engine.id, voice.id) : null;
  // An engine that isn't running would first have to load its model.
  const ordered = engine?.availability === "ready" ? [live, shipped] : [shipped, live];
  return ordered.filter((u): u is string => u !== null);
}
