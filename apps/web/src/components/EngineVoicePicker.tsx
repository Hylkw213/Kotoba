import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useReaderStore } from "../store/reader";
import { useModelsStore, visibleEngines } from "../store/models";
import { usePlayerOptional } from "../player/PlayerContext";
import * as api from "../api/client";
import type { Engine, VoiceRef } from "../api/types";
import { AVAILABILITY_LABEL, availabilityReason, availabilityTone, gpuHint, isEngineSelectable, shortReason } from "./engineAvailability";
import { useEscapeToClose } from "../ui/hooks/useEscapeToClose";
import { useAsyncAction } from "../lib/useAsyncAction";
import { BlendForm, MAX_BLEND, type BlendPart } from "./BlendForm";
import { CloneForm } from "./CloneForm";
import { DesignForm } from "./DesignForm";
import { MixedVoices } from "./MixedVoices";
import { PaceForm } from "./PaceForm";
import { RecordingVoice } from "./RecordingVoice";
import {
  Button,
  Chip,
  EmptyState,
  ErrorText,
  IconButton,
  InlineConfirm,
  Modal,
  ModalHeader,
  RowButton,
  StatusDot,
  TextInput,
} from "../ui";
import { IconCheck, IconPlay, IconStar, IconStop, IconTrash } from "../ui/icons";
import { formatSize } from "../lib/prepareEstimate";
import { useFavouriteVoices } from "../lib/useFavouriteVoices";
import { useVoicePreview } from "../lib/useVoicePreview";
import { previewUrls, resolveVoiceRef, type ResolvedVoice } from "../lib/voiceRefs";
import { RECORDING } from "../lib/recording";
import { voiceNames } from "../store/recordings";
import { loadSampleIndex, type SampleIndex, type Voice } from "../lib/voiceSamples";
import { languageMismatch, languageName, sameLanguage, voiceLanguage } from "../lib/language";

/** The engine card's own status text — distinct from `AVAILABILITY_LABEL`
 * (the terse badge word used elsewhere, e.g. `StatusBanner`): here there's
 * room to say something a first-time user can act on, not just an engine
 * state's name. `loading` folds in `availabilityReason`'s progress text
 * (e.g. "downloading 45%") so the header IS the progress indicator for
 * that state — see the `!== "loading"` guard on `.engine-card-reason`
 * below, which would otherwise repeat the exact same text underneath. */
function cardStatusText(engine: Engine): string {
  // See `availabilityReason` — checked first because the VRAM governor
  // refuses admission without ever touching `availability` (almost always
  // still "idle" while waiting), so the switch below would otherwise show
  // "Not loaded — loads on select" instead of explaining the actual wait.
  if (engine.waiting_for_vram) {
    return "Waiting for VRAM";
  }
  switch (engine.availability) {
    case "idle":
      return "Not loaded — loads on select";
    case "ready":
      return "Loaded";
    case "loading": {
      const reason = availabilityReason(engine);
      return reason ? shortReason(reason) : "Loading…";
    }
    default:
      return AVAILABILITY_LABEL[engine.availability];
  }
}

/** The engine's device as a listener reads it. PyTorch's ROCm build calls an
 * AMD card `cuda` too, so showing `engine.device` as it is reads as NVIDIA on
 * an AMD card (#218): say "GPU" or "CPU" instead. */
export function deviceLabel(device: string): string {
  const kind = device.toLowerCase().split(":")[0];
  if (kind === "cpu") return "CPU";
  if (kind === "cuda" || kind === "rocm" || kind === "hip" || kind === "mps" || kind === "xpu") return "GPU";
  return device;
}

/** Whether `voice.gender` is already stated in `voice.description` (e.g.
 * Kokoro's "American English, female") — showing the gender badge on top
 * of that is pure repetition. */
function isGenderRedundant(voice: Engine["voices"][number]): boolean {
  if (!voice.gender || !voice.description) return false;
  return voice.description.toLowerCase().includes(voice.gender.toLowerCase());
}

/** A voice's `language_label`, defaulted the same way the wire schema
 * defaults it (`engines/common/schemas.py::Voice.language_label`) for a
 * voice that predates the field. */
function languageLabelOf(voice: Engine["voices"][number]): string {
  return voice.language_label || "English";
}

/** Groups `voices` by `language_label`, preserving each group's voices in
 * their original (catalog) order. Exported for `EngineVoicePicker.test.tsx`. */
export function groupVoicesByLanguage(
  voices: Engine["voices"],
): Map<string, Engine["voices"]> {
  const groups = new Map<string, Engine["voices"]>();
  for (const voice of voices) {
    const label = languageLabelOf(voice);
    const existing = groups.get(label);
    if (existing) existing.push(voice);
    else groups.set(label, [voice]);
  }
  return groups;
}

/** Voices a picker should offer: installed ones (absent flag = installed)
 * plus blends, and always `currentVoiceId` even if not installed. Exported
 * for tests. */
export function pickableVoices(voices: Engine["voices"], currentVoiceId: string | null): Engine["voices"] {
  return voices.filter((v) => v.installed !== false || v.id === currentVoiceId);
}

/** Orders language-section labels: `preferredLabel` (the open book's
 * language, when its voice doesn't speak it) first, then `currentLabel`
 * (the current voice's language, if any), then "American English", then
 * "British English", then everything else alphabetically — per the user
 * feedback that English variants should be their own top-level sections
 * rather than one flat 28-voice list. Exported for
 * `EngineVoicePicker.test.tsx`. */
export function orderLanguageLabels(
  labels: string[],
  currentLabel: string | null,
  preferredLabel: string | null = null,
): string[] {
  function priority(label: string): number {
    if (preferredLabel && label === preferredLabel) return -1;
    if (currentLabel && label === currentLabel) return 0;
    if (label === "American English") return 1;
    if (label === "British English") return 2;
    return 3;
  }
  return [...labels].sort((a, b) => {
    const diff = priority(a) - priority(b);
    return diff !== 0 ? diff : a.localeCompare(b);
  });
}

/** Case-insensitive match on name, id, gender, description and language. */
export function matchesQuery(voice: Engine["voices"][number], query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [voice.name, voice.id, voice.gender, voice.description, languageLabelOf(voice)].some((f) =>
    (f ?? "").toLowerCase().includes(q),
  );
}

const MINE = "My voices";

/** A voice the user made (an older engine only marks its blends). */
function isOwnVoice(voice: Voice): boolean {
  return !!voice.blend || !!voice.made;
}

/** One section per language (the user's own voices in theirs, last), ordered by
 * `orderLanguageLabels`. Also used by the Prepare dialog. */
export function sectionsOf(
  voices: Engine["voices"],
  currentLabel: string | null,
  bookLabel: string | null,
): [string, Engine["voices"]][] {
  const groups = groupVoicesByLanguage(voices.filter((v) => !isOwnVoice(v)));
  const mine = voices.filter(isOwnVoice);
  const out: [string, Engine["voices"]][] = orderLanguageLabels(Array.from(groups.keys()), currentLabel, bookLabel).map(
    (l) => [l, groups.get(l) ?? []],
  );
  if (mine.length) out.push([MINE, mine]);
  return out;
}

/** The voice panel, opened from `PlayerBar` (and, in "choose default"
 * mode, from Settings; see `onSelect`/`selected`). One list per engine:
 * a search box, a chip per language (plus My voices), and every voice with
 * ▶ preview (installed or not, see `previewUrls`) and a favourite star.
 * Favourites, and the voices this book already has audio in, are listed
 * first, across every engine. Click a voice to use it. With more than one
 * engine, tabs switch between them.
 *
 * "Blend voices" (engines with `supports_blends`) turns the list into a
 * multiple choice: the ticked voices get a slider each in the footer
 * (`BlendForm`). "Describe a voice", "Clone a voice"
 * and "Change the pace" make one there instead (`DesignForm`, `CloneForm`,
 * `PaceForm`), for engines that list languages for it.
 * The user's own voices are deleted from their row.
 *
 * By default, selecting a voice calls `player.setEngineVoice` for the open
 * book. If that book is downloaded (`audio_mode = 'full'`), it asks first:
 * the api downloads it again in the new voice and removes the old voice's
 * audio once that's complete (`generation.revoice`).
 *
 * With `panel` (the player bar) it is docked to the right of the page
 * instead of a dialog over it, and stays open after a choice, so voices can
 * be compared while the text stays in view. Nothing about it is modal.
 *
 * With `onSelect(engineId, voiceId)` it is a plain chooser (the Settings
 * default voice): selecting calls `onSelect`, `selected` marks the current
 * voice, and the open book is never touched. That mode is mounted outside
 * any `PlayerProvider`, so `player` (from `usePlayerOptional()`) is `null`
 * there and only used when `onSelect` is absent. */
export function EngineVoicePicker({
  onClose,
  onSelect,
  selected,
  panel = false,
}: {
  onClose: () => void;
  panel?: boolean;
  onSelect?: (engineId: string, voiceId: string) => void;
  selected?: { engineId: string; voiceId: string };
}) {
  const allEngines = useReaderStore((s) => s.engines);
  const keepEarlier = useReaderStore((s) => s.settings?.keep_earlier_voices ?? true);
  const models = useModelsStore((s) => s.models);
  const downloadModel = useModelsStore((s) => s.download);
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const doc = useReaderStore((s) => s.currentDoc);
  const player = usePlayerOptional();

  const currentEngineId = selected ? selected.engineId : doc?.engine_id ?? null;
  const currentVoiceId = selected ? selected.voiceId : doc?.voice_id ?? null;
  // Voice models that aren't downloaded aren't offered (ADR 0038), except
  // the one this book or default already uses.
  const engines = useMemo(() => {
    const shown = visibleEngines(allEngines, models);
    const current = allEngines.find((e) => e.id === currentEngineId);
    return current && !shown.includes(current) ? [...shown, current] : shown;
  }, [allEngines, models, currentEngineId]);
  // Only when choosing for the open book (not the Settings default).
  const mismatch = !selected && doc ? languageMismatch(doc, engines) : null;
  const bookLanguage = mismatch?.docLanguage ?? null;
  const speaksBook = (e: Engine) =>
    !!bookLanguage && pickableVoices(e.voices, null).some((v) => sameLanguage(voiceLanguage(v), bookLanguage));
  const hasVoiceForBook = engines.some(speaksBook);

  // Opened to give a book a voice in its language: at a model that has one.
  const [engineId, setEngineId] = useState<string | null>(
    (engines.find((e) => e.id === currentEngineId && speaksBook(e)) ?? engines.find((e) => isEngineSelectable(e) && speaksBook(e)))?.id ??
      currentEngineId ?? engines.find(isEngineSelectable)?.id ?? engines[0]?.id ?? null,
  );
  const engine = engines.find((e) => e.id === engineId) ?? engines[0];
  /** The voices being blended; null = not blending. */
  const [blend, setBlend] = useState<BlendPart[] | null>(null);
  const [creating, setCreating] = useState(false);
  /** Which form to make a voice with is open. */
  const [making, setMaking] = useState<"design" | "clone" | "pace" | null>(null);
  /** Voices made here: each one brings up the My voices list. */
  const [voicesMade, setVoicesMade] = useState(0);
  const [confirm, setConfirm] = useState<{ engineId: string; voiceId: string } | null>(null);
  /** One of the user's own voices, about to be deleted. */
  const [deleting, setDeleting] = useState<{ engineId: string; voice: Voice } | null>(null);

  const preview = useVoicePreview();
  const { favourites, isFavourite, toggleFavourite } = useFavouriteVoices();

  const [index, setIndex] = useState<SampleIndex>({});
  useEffect(() => {
    let live = true;
    void loadSampleIndex().then((i) => live && setIndex(i));
    return () => {
      live = false;
    };
  }, []);

  // Not for the Settings default.
  const docId = selected ? null : doc?.id ?? null;
  const isCurrent = (engineId: string, voiceId: string) => engineId === currentEngineId && voiceId === currentVoiceId;

  const stepBack = () => (deleting ? setDeleting(null) : blend ? stopBlending() : making ? stopMaking() : onClose());
  // As a dialog, <Modal> handles Escape; the docked panel isn't one.
  useEscapeToClose(stepBack, { modal: false, enabled: panel });

  // The panel is the next stop for the keyboard, but it doesn't trap it.
  const panelRef = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (panel) panelRef.current?.focus({ preventScroll: true });
  }, [panel]);

  const { run, error, clear } = useAsyncAction();

  function voiceName(eId: string | null, voiceId: string | null): string {
    if (!eId || !voiceId) return "";
    if (eId === RECORDING) return voiceNames({ engine_id: eId, voice_id: voiceId }, allEngines).voice ?? "";
    return resolveVoiceRef({ engine_id: eId, voice_id: voiceId }, allEngines, models, index).voice.name;
  }

  async function apply(eId: string, voiceId: string): Promise<void> {
    // The book goes on in the new voice, not for a moment in the old one.
    preview.stop({ resume: false });
    const ok = await run(async () => {
      if (onSelect) onSelect(eId, voiceId);
      else if (player) await player.setEngineVoice(eId, voiceId);
    });
    preview.resume();
    if (!ok) return;
    if (!panel) onClose();
    setConfirm(null);
    if (eId !== RECORDING) setEngineId(eId);
  }

  /** A downloaded book changing voice is a re-download: ask first. */
  function choose(eId: string, voiceId: string): void {
    const changed = !isCurrent(eId, voiceId);
    if (!changed && panel) return;
    if (changed && !onSelect && doc?.audio_mode === "full" && eId !== RECORDING) {
      setConfirm({ engineId: eId, voiceId });
      return;
    }
    void apply(eId, voiceId);
  }

  function startBlend(): void {
    // Picking voices takes a moment: the model can load meanwhile. Only a
    // head start, so it doesn't matter if that fails.
    if (engine && !engine.loaded) api.preloadEngine(engine.id).catch(() => {});
    // Start from the current voice, unless that is a blend itself.
    const current = engine?.id === currentEngineId ? engine?.voices.find((v) => v.id === currentVoiceId) : undefined;
    setBlend(current && !current.blend ? [{ id: current.id, name: current.name, weight: 50 }] : []);
  }

  function toggleBlendVoice(voice: Voice): void {
    setBlend((parts) => {
      if (!parts) return parts;
      if (parts.some((p) => p.id === voice.id)) return parts.filter((p) => p.id !== voice.id);
      return parts.length < MAX_BLEND ? [...parts, { id: voice.id, name: voice.name, weight: 50 }] : parts;
    });
  }

  async function createBlend(eId: string, name: string): Promise<void> {
    if (!blend) return;
    setCreating(true);
    let id: string | null = null;
    await run(async () => {
      id = (await api.createBlend(eId, name, blend.map((p) => ({ voice: p.id, weight: p.weight })))).id;
      await loadEngines();
    });
    setCreating(false);
    if (id === null) return;
    setBlend(null);
    setVoicesMade((n) => n + 1);
    choose(eId, id);
  }

  function stopBlending(): void {
    preview.stop();
    clear();
    setBlend(null);
  }

  function stopMaking(): void {
    preview.stop();
    clear();
    setMaking(null);
  }

  /** Makes a voice, shows it under My voices and uses it. */
  async function saveOwnVoice(eId: string, make: () => Promise<{ id: string }>): Promise<boolean> {
    let id: string | null = null;
    await run(async () => {
      id = (await make()).id;
      await loadEngines();
    });
    if (id === null) return false;
    stopMaking();
    setVoicesMade((n) => n + 1);
    choose(eId, id);
    return true;
  }

  async function deleteOwnVoice(eId: string, voiceId: string): Promise<void> {
    setDeleting(null);
    preview.stop();
    await run(async () => {
      await api.deleteVoice(eId, voiceId);
      await loadEngines();
    });
  }

  async function downloadModelFor(eId: string): Promise<void> {
    await run(() => downloadModel(eId));
  }

  function togglePreview(eId: string, voice: Voice): void {
    preview.toggle(`${eId}:${voice.id}`, previewUrls(eId, voice, allEngines, index));
  }

  /** The parts of a row that are the same in every list. */
  function rowProps(eId: string, voice: Voice) {
    return {
      voice,
      hasPreview: previewUrls(eId, voice, allEngines, index).length > 0,
      previewing: preview.playing === `${eId}:${voice.id}`,
      onTogglePreview: () => togglePreview(eId, voice),
      favourite: isFavourite(eId, voice.id),
      onToggleFavourite: () => toggleFavourite(eId, voice.id),
      onChoose: () => choose(eId, voice.id),
      // Not while a form is open, which may be using the voice.
      onDelete: isOwnVoice(voice) && !making ? () => setDeleting({ engineId: eId, voice }) : undefined,
    };
  }

  /** A row in a list across voice models: what it offers depends on its
   * model too. */
  function refRow(ref: VoiceRef) {
    const r = resolveVoiceRef(ref, allEngines, models, index);
    const about = allEngines.length > 1 || r.state === "model-off" ? r.modelName : undefined;
    return (
      <VoiceRow
        key={`${ref.engine_id}:${ref.voice_id}`}
        {...rowProps(ref.engine_id, r.voice)}
        selected={isCurrent(ref.engine_id, ref.voice_id)}
        about={about}
        state={r.state}
        modelAction={r.state === "model-off" ? modelActionLabel(r) : undefined}
        onModelAction={() => void downloadModelFor(ref.engine_id)}
      />
    );
  }

  const selectable = engine ? isEngineSelectable(engine) : false;
  const reason = engine ? availabilityReason(engine) : null;
  const listen = { playing: preview.playing, toggle: (key: string, url: string) => preview.toggle(key, [url]), run };
  const labelled = (codes: string[] | undefined) =>
    (codes ?? []).map((code) => ({
      code,
      label: engine?.voices.find((v) => v.language === code)?.language_label ?? languageName(code),
    }));
  const designLanguages = labelled(engine?.voice_design_languages);
  const cloneLanguages = labelled(engine?.voice_clone_languages);
  /** The open book's language if it is one of these, else English. */
  const startLanguage = (languages: { code: string }[]) =>
    (languages.find((l) => l.code === doc?.language) ??
      languages.find((l) => sameLanguage(l.code, doc?.language ?? "en-US")) ??
      languages[0]).code;
  const paceVoices = (engine?.voices ?? []).filter(
    (v) => v.made !== "pace" && engine?.voice_pace_languages?.includes(voiceLanguage(v) ?? ""),
  );
  const canMake =
    !!engine?.supports_blends || designLanguages.length > 0 || cloneLanguages.length > 0 || paceVoices.length > 0;

  const content = (
    <>
        <ModalHeader title="Voice" onClose={onClose} />

        {error && <ErrorText as="div" className="settings-error voice-picker-error">{error}</ErrorText>}
        <div className="voice-picker-body">
          {mismatch && (
            <p className="settings-note voice-picker-language-note" role="note">
              This book is in {languageName(mismatch.docLanguage)}, but the current voice speaks{" "}
              {mismatch.voiceLabel}.
              {!mismatch.hasVoice
                ? ` No voice speaks ${languageName(mismatch.docLanguage)} yet, so it is read with ${mismatch.voiceLabel} pronunciation.`
                : !hasVoiceForBook &&
                  ` No ${languageName(mismatch.docLanguage)} voice is installed yet.`}
            </p>
          )}
          {docId && !blend && !making && (
            <RecordingVoice docId={docId} selected={currentEngineId === RECORDING} onChoose={choose} />
          )}
          {docId && !blend && currentEngineId !== RECORDING && (
            <MixedVoices
              docId={docId}
              voiceKey={`${currentEngineId}|${currentVoiceId}`}
              voiceName={voiceName}
              engines={engines}
            />
          )}
          {favourites.length > 0 && !blend && (
            <VoiceGroup title="Favourites">{favourites.map((f) => refRow(f))}</VoiceGroup>
          )}
          {engines.length === 0 && <EmptyState>No engines configured.</EmptyState>}
          {engines.length > 1 && (
            <div className="voice-picker-engines" role="tablist" aria-label="Engine">
              {engines.map((e) => (
                <Chip
                  key={e.id}
                  role="tab"
                  selected={e.id === engine?.id}
                  className="voice-picker-engine-tab"
                  onClick={() => {
                    if (e.id === engine?.id) return;
                    setEngineId(e.id);
                    clear();
                    if (blend) stopBlending();
                    if (making) stopMaking();
                  }}
                >
                  <StatusDot tone={availabilityTone(e.availability)} />
                  {e.display_name}
                  {e.id === currentEngineId && <span className="engine-card-current-badge">Current</span>}
                </Chip>
              ))}
            </div>
          )}
          {engine && (
            <div className={`voice-picker-engine availability-${engine.availability}`}>
              <span className="engine-card-status">
                <StatusDot tone={availabilityTone(engine.availability)} />
                {engines.length === 1 && <span className="voice-picker-engine-name">{engine.display_name}</span>}
                {cardStatusText(engine)}
              </span>
              <span className="engine-card-meta">
                {engine.license && <span>{engine.license}</span>}
                <span>{gpuHint(engine)}</span>
                {engine.loaded && engine.device && <span>{deviceLabel(engine.device)}</span>}
                {engine.loaded && typeof engine.vram_used_mb === "number" && (
                  <span>{Math.round(engine.vram_used_mb)} MB</span>
                )}
              </span>
              {reason && engine.availability !== "loading" && (
                <span className="engine-card-reason" title={reason}>{shortReason(reason)}</span>
              )}
            </div>
          )}
          {docId && engine && currentEngineId && engine.id !== currentEngineId && currentEngineId !== RECORDING && (
            <p className="settings-note voice-picker-language-note" role="note">
              One book can't mix voice models. Pick a voice here and it reads the whole book, also the parts you've
              already heard once you go back to them.
            </p>
          )}
          {engine && selectable && (
            <VoiceList
              key={engine.id}
              engine={engine}
              currentVoiceId={engine.id === currentEngineId ? currentVoiceId : null}
              bookLanguage={bookLanguage}
              rowProps={(voice) => rowProps(engine.id, voice)}
              blend={blend?.map((p) => p.id) ?? null}
              onToggleBlend={toggleBlendVoice}
              voicesMade={voicesMade}
              scrollToCurrent={favourites.length === 0}
            />
          )}
        </div>

        {deleting ? (
          <div className="voice-picker-footer">
          <InlineConfirm
            layout="block"
            className="voice-picker-confirm"
            label={`Delete ${deleting.voice.name}`}
            confirmLabel="Delete"
            cancelLabel="Keep"
            focusCancel
            onConfirm={() => void deleteOwnVoice(deleting.engineId, deleting.voice.id)}
            onCancel={() => setDeleting(null)}
          >
            <p>
              Delete <strong>{deleting.voice.name}</strong>?{" "}
              {deleting.voice.made === "clone" || deleting.voice.made === "design"
                ? "This voice can't be made again exactly."
                : "This can't be undone."}
            </p>
          </InlineConfirm>
          </div>
        ) : confirm ? (
          <div className="voice-picker-footer">
          <InlineConfirm
            layout="block"
            tone="normal"
            className="voice-picker-confirm"
            label="Download again in the new voice"
            confirmLabel={<>Download in {voiceName(confirm.engineId, confirm.voiceId)}</>}
            onConfirm={() => void apply(confirm.engineId, confirm.voiceId)}
            onCancel={() => setConfirm(null)}
          >
            <p>
              {doc?.prepared_at ? "This book is downloaded" : "This book is being downloaded"} in{" "}
              <strong>{voiceName(currentEngineId, currentVoiceId)}</strong>.{" "}
              {currentEngineId === RECORDING ? (
                <>
                  Switching has Kotoba make it in <strong>{voiceName(confirm.engineId, confirm.voiceId)}</strong>. The audiobook stays: you
                  can go back to it.
                </>
              ) : keepEarlier && confirm.engineId === currentEngineId ? (
                <>
                  What you've already heard stays as it is; the rest is downloaded again in{" "}
                  <strong>{voiceName(confirm.engineId, confirm.voiceId)}</strong>. Audio you no longer hear is removed once
                  that's complete.
                </>
              ) : (
                <>
                  Switching downloads it again in <strong>{voiceName(confirm.engineId, confirm.voiceId)}</strong>; the{" "}
                  {voiceName(currentEngineId, currentVoiceId)} audio is removed once that's complete.
                </>
              )}
            </p>
          </InlineConfirm>
          </div>
        ) : (
          engine &&
          canMake &&
          selectable && (
            <div className="voice-picker-footer">
              {blend ? (
                <BlendForm
                  parts={blend}
                  listen={listen}
                  onTry={(components) => api.tryBlend(engine.id, components)}
                  loading={engine.availability === "loading" ? engine.display_name : null}
                  busy={creating}
                  onWeight={(id, weight) =>
                    setBlend((parts) => parts && parts.map((p) => (p.id === id ? { ...p, weight } : p)))
                  }
                  onRemove={(id) => setBlend((parts) => parts && parts.filter((p) => p.id !== id))}
                  onCancel={stopBlending}
                  onCreate={(name) => void createBlend(engine.id, name)}
                />
              ) : making === "design" ? (
                <DesignForm
                  key={engine.id}
                  engineId={engine.id}
                  languages={designLanguages}
                  initialLanguage={startLanguage(designLanguages)}
                  playing={preview.playing}
                  onTogglePlay={(key, url) => preview.toggle(key, [url])}
                  onCancel={stopMaking}
                  onSave={(takeId, name) => saveOwnVoice(engine.id, () => api.saveDesign(engine.id, takeId, name))}
                />
              ) : making === "clone" ? (
                <CloneForm
                  key={engine.id}
                  languages={cloneLanguages}
                  initialLanguage={startLanguage(cloneLanguages)}
                  listen={listen}
                  onTry={(file, language) => api.tryClone(engine.id, file, language)}
                  onCancel={stopMaking}
                  onSave={(file, name, language) =>
                    saveOwnVoice(engine.id, () => api.cloneVoice(engine.id, file, name, language))
                  }
                />
              ) : making === "pace" ? (
                <PaceForm
                  key={engine.id}
                  voices={paceVoices}
                  listen={listen}
                  onTry={(voice, pace) => api.tryPace(engine.id, voice, pace)}
                  initialVoice={
                    (paceVoices.find((v) => isCurrent(engine.id, v.id)) ??
                      paceVoices.find((v) => sameLanguage(voiceLanguage(v), doc?.language ?? "en-US")) ??
                      paceVoices[0]).id
                  }
                  onCancel={stopMaking}
                  onSave={(voice, pace, name) =>
                    saveOwnVoice(engine.id, () => api.paceVoice(engine.id, name, voice, pace))
                  }
                />
              ) : (
                <div className="voice-picker-make">
                  {engine.supports_blends && (
                    <Button className="voice-picker-manage" onClick={startBlend}>
                      Blend voices
                    </Button>
                  )}
                  {designLanguages.length > 0 && (
                    <Button className="voice-picker-manage" onClick={() => setMaking("design")}>
                      Describe a voice
                    </Button>
                  )}
                  {cloneLanguages.length > 0 && (
                    <Button className="voice-picker-manage" onClick={() => setMaking("clone")}>
                      Clone a voice
                    </Button>
                  )}
                  {paceVoices.length > 0 && (
                    <Button className="voice-picker-manage" onClick={() => setMaking("pace")}>
                      Change the pace
                    </Button>
                  )}
                </div>
              )}
            </div>
          )
        )}
    </>
  );

  if (panel) {
    // Outside the player bar, whose own stacking would trap it.
    return createPortal(
        <section
          id={VOICE_PANEL_ID}
          ref={panelRef}
          className="voice-picker voice-panel"
          aria-label="Voice"
          tabIndex={-1}
          onKeyDown={(e) => {
            // Space presses the focused button instead of playing the book.
            if (e.key === " " && (e.target as HTMLElement).closest("button")) e.nativeEvent.stopPropagation();
          }}
        >
          {content}
        </section>,
      document.body,
    );
  }
  return (
    <Modal
      label="Voice"
      className="voice-picker"
      onClose={onClose}
      onEscape={stepBack}
      initialFocus=".voice-row.selected .voice-row-select"
    >
      {content}
    </Modal>
  );
}

/** The docked panel's element id, for the player bar button's `aria-controls`. */
export const VOICE_PANEL_ID = "voice-panel";

function modelActionLabel({ model, modelName }: ResolvedVoice): string {
  const size = formatSize(model?.download_mb);
  return `Download ${modelName}${size ? ` \u00b7 ${size}` : ""}`;
}

export function VoiceGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="voice-picker-section voice-picker-group" role="group" aria-label={title}>
      <div className="voice-picker-section-name" aria-hidden="true">{title}</div>
      {children}
    </div>
  );
}

/** One voice: ▶ sample (if there is one), the voice itself, its favourite
 * star and, when it can't be used yet, what to do about that. While
 * blending (`ticked` set) the row is a checkbox instead. Also the Prepare
 * dialog's rows (#338). */
export function VoiceRow({
  voice,
  selected,
  state,
  about,
  hasPreview,
  previewing,
  onTogglePreview,
  favourite,
  onToggleFavourite,
  onChoose,
  onDelete,
  ticked,
  tickDisabled,
  modelAction,
  onModelAction,
  rowRef,
}: {
  voice: Voice;
  selected: boolean;
  state: ResolvedVoice["state"];
  /** Replaces the voice's own description. */
  about?: string;
  hasPreview: boolean;
  previewing: boolean;
  onTogglePreview: () => void;
  favourite?: boolean;
  /** Left out: no star (a voice of this book alone). */
  onToggleFavourite?: () => void;
  onChoose: () => void;
  /** Only the user's own voices can be deleted. */
  onDelete?: () => void;
  ticked?: boolean;
  tickDisabled?: boolean;
  modelAction?: string;
  onModelAction?: () => void;
  rowRef?: React.Ref<HTMLDivElement>;
}) {
  const ready = state === "ready";
  const description = about ?? voice.description;
  const blending = ticked !== undefined;
  const highlighted = blending ? ticked : selected;
  return (
    <div ref={rowRef} className={`voice-row${highlighted ? " selected" : ""}${ready ? "" : " not-installed"}`} data-voice={voice.id}>
      {hasPreview ? (
        <IconButton
          round
          className="voice-row-preview"
          label={previewing ? `Stop preview of ${voice.name}` : `Preview ${voice.name}`}
          onClick={onTogglePreview}
        >
          {previewing ? <IconStop /> : <IconPlay />}
        </IconButton>
      ) : (
        <span className="voice-row-preview" aria-hidden="true" />
      )}
      <RowButton
        highlight={!highlighted}
        className="voice-row-select"
        role={blending ? "checkbox" : undefined}
        aria-checked={blending ? ticked : undefined}
        aria-current={(!blending && selected) || undefined}
        disabled={!ready || tickDisabled}
        onClick={onChoose}
      >
        {highlighted && (
          <span className="voice-row-check" aria-hidden="true">
            <IconCheck />
          </span>
        )}
        <span className="voice-row-name" title={voice.name}>{voice.name}</span>
        {voice.gender && !voice.blend && !isGenderRedundant(voice) && <span className="voice-row-gender">{voice.gender}</span>}
        {description && (
          <span className="voice-row-description" title={description}>
            {description}
          </span>
        )}
      </RowButton>
      {modelAction && (
        <Button size="sm" className="voice-manager-action voice-row-download" onClick={onModelAction}>
          {modelAction}
        </Button>
      )}
      {state === "waiting" && <span className="voice-row-state">Not ready yet</span>}
      {state === "unavailable" && <span className="voice-row-state">Not available</span>}
      {onDelete && !blending && (
        <IconButton
          size="sm"
          round
          className="voice-row-icon"
          label={`Delete ${voice.name}`}
          title="Delete this voice"
          onClick={onDelete}
        >
          <IconTrash />
        </IconButton>
      )}
      {onToggleFavourite && (
        <IconButton
          size="sm"
          round
          className="voice-row-icon voice-row-favourite"
          label={`Favourite ${voice.name}`}
          aria-pressed={favourite}
          title={favourite ? "Remove from favourites" : "Add to favourites"}
          onClick={onToggleFavourite}
        >
          <IconStar on={!!favourite} />
        </IconButton>
      )}
    </div>
  );
}

/** The chip a voice is listed under: its language, or My voices. */
export function sectionLabelOf(voice: Voice): string {
  return isOwnVoice(voice) ? MINE : languageLabelOf(voice);
}

/** The search box, one chip per section (language, My voices) and the rows
 * of the chosen section; a search looks through every section at once,
 * under headings. The voice panel's list and the Prepare dialog's (#338)
 * are both this. */
export function VoiceBrowser({
  sections,
  initialChip,
  renderRow,
  jumpTo,
  rowsClassName,
}: {
  /** From `sectionsOf`: the chips, in order. */
  sections: [string, Engine["voices"]][];
  /** The chip that starts selected (the first when null or gone). */
  initialChip: string | null;
  renderRow: (voice: Voice) => ReactNode;
  /** Clears the search and shows `chip` whenever `key` is set or changes
   * (0 = never). */
  jumpTo?: { chip: string; key: number };
  /** Wraps the rows (not the search or chips) in a box with this class, so
   * a dialog can scroll the rows alone. */
  rowsClassName?: string;
}) {
  const labels = sections.map(([l]) => l);
  const count = sections.reduce((n, [, vs]) => n + vs.length, 0);
  const [query, setQuery] = useState("");
  const [chip, setChip] = useState<string | null>(initialChip ?? labels[0] ?? null);
  const activeChip = chip && labels.includes(chip) ? chip : labels[0] ?? null;
  const searching = query.trim() !== "";

  const jumpKey = jumpTo?.key ?? 0;
  const jumpChip = jumpTo?.chip ?? null;
  useEffect(() => {
    if (jumpKey === 0) return;
    setQuery("");
    setChip(jumpChip);
  }, [jumpKey, jumpChip]);

  const shown: [string, Engine["voices"]][] = searching
    ? sections.map(([l, vs]) => [l, vs.filter((v) => matchesQuery(v, query))] as [string, Engine["voices"]]).filter(([, vs]) => vs.length > 0)
    : sections.filter(([l]) => labels.length <= 1 || l === activeChip);

  const rows = shown.map(([label, vs]) => (
    <div key={label} className="voice-picker-section">
      {searching && labels.length > 1 && <div className="voice-picker-section-name">{label}</div>}
      {vs.map(renderRow)}
    </div>
  ));

  return (
    <div className="voice-picker-voices">
      {count > 6 && (
        <TextInput
          type="search"
          className="voice-picker-search"
          placeholder="Search voices"
          aria-label="Search voices"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      )}
      {labels.length > 1 && !searching && (
        <div className="voice-picker-chips" role="group" aria-label="Language">
          {sections.map(([label, vs]) => (
            <Chip
              key={label}
              className="voice-picker-chip"
              selected={label === activeChip}
              count={vs.length}
              onClick={() => setChip(label)}
            >
              {label}
            </Chip>
          ))}
        </div>
      )}
      {count === 0 && <EmptyState>No voices yet.</EmptyState>}
      {searching && shown.length === 0 && <EmptyState>No voices match “{query.trim()}”.</EmptyState>}
      {rowsClassName ? <div className={rowsClassName}>{rows}</div> : rows}
    </div>
  );
}

/** The voice panel's list for one engine: `VoiceBrowser` over its voices,
 * starting on the open book's language or the current voice's. */
function VoiceList({
  engine,
  currentVoiceId,
  bookLanguage,
  rowProps,
  blend,
  onToggleBlend,
  voicesMade,
  scrollToCurrent,
}: {
  engine: Engine;
  currentVoiceId: string | null;
  /** Set when the open book's language differs from its voice's: that
   * language's chip goes first and starts selected. */
  bookLanguage: string | null;
  rowProps: (voice: Voice) => Omit<Parameters<typeof VoiceRow>[0], "selected" | "state">;
  /** The ids ticked for a blend; null = not blending. */
  blend: string[] | null;
  onToggleBlend: (voice: Voice) => void;
  voicesMade: number;
  /** Bring the current voice into view on open (not past the groups above
   * the list). */
  scrollToCurrent: boolean;
}) {
  // A blend is made of the engine's own voices, not of other blends.
  const voices = pickableVoices(engine.voices, currentVoiceId).filter((v) => !blend || !v.blend);
  const currentVoice = currentVoiceId != null ? voices.find((v) => v.id === currentVoiceId) : undefined;
  const currentLabel = currentVoice ? sectionLabelOf(currentVoice) : null;
  const bookVoice = bookLanguage
    ? voices.find((v) => !isOwnVoice(v) && sameLanguage(voiceLanguage(v), bookLanguage))
    : undefined;
  const bookLabel = bookVoice ? languageLabelOf(bookVoice) : null;
  const sections = sectionsOf(voices, currentLabel === MINE ? null : currentLabel, bookLabel);

  const selectedRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (scrollToCurrent) selectedRef.current?.scrollIntoView?.({ block: "nearest" });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on open only
  }, []);

  function row(voice: Voice) {
    const isSelected = voice.id === currentVoiceId;
    return (
      <VoiceRow
        key={voice.id}
        {...rowProps(voice)}
        selected={isSelected}
        state="ready"
        {...(blend && {
          ticked: blend.includes(voice.id),
          tickDisabled: blend.length >= MAX_BLEND && !blend.includes(voice.id),
          onChoose: () => onToggleBlend(voice),
        })}
        rowRef={isSelected ? selectedRef : undefined}
      />
    );
  }

  return (
    <VoiceBrowser
      sections={sections}
      initialChip={bookLabel ?? currentLabel}
      renderRow={row}
      jumpTo={{ chip: MINE, key: voicesMade }}
    />
  );
}
