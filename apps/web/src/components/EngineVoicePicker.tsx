import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useReaderStore } from "../store/reader";
import { useModelsStore, visibleEngines } from "../store/models";
import { usePlayerOptional } from "../player/PlayerContext";
import * as api from "../api/client";
import type { Engine, VoiceRef } from "../api/types";
import { AVAILABILITY_LABEL, availabilityReason, gpuHint, isEngineSelectable, shortReason } from "./engineAvailability";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useModalFocus } from "../lib/useModalFocus";
import { useAsyncAction } from "../lib/useAsyncAction";
import { VoiceManager } from "./VoiceManager";
import { IconClose, IconCheck, IconPlay, IconStar, IconStop } from "./modalIcons";
import { formatSize } from "../lib/prepareEstimate";
import { useFavouriteVoices } from "../lib/useFavouriteVoices";
import { useVoicePreview } from "../lib/useVoicePreview";
import { previewUrls, resolveVoiceRef, type ResolvedVoice } from "../lib/voiceRefs";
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

/** Voices the picker lists for one engine: installed ones and blends,
 * `currentVoiceId` always, and -- when the engine can download voices --
 * the not-yet-downloaded ones too (shown with a Download button). Within
 * the catalog order, downloaded voices come first. Exported for tests. */
export function listedVoices(engine: Engine, currentVoiceId: string | null): Engine["voices"] {
  const canDownload = !!engine.supports_voice_management;
  const shown = engine.voices.filter((v) => canDownload || v.installed !== false || v.id === currentVoiceId);
  const rank = (v: Engine["voices"][number]) => (v.installed === false && v.id !== currentVoiceId ? 1 : 0);
  return shown
    .map((v, i) => [v, i] as const)
    .sort(([a, i], [b, j]) => rank(a) - rank(b) || i - j)
    .map(([v]) => v);
}

/** Case-insensitive match on name, id, gender, description and language. */
export function matchesQuery(voice: Engine["voices"][number], query: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  return [voice.name, voice.id, voice.gender, voice.description, languageLabelOf(voice)].some((f) =>
    (f ?? "").toLowerCase().includes(q),
  );
}

const BLENDS = "Blends";

/** One section per language (blends in their own, last), ordered by
 * `orderLanguageLabels`. */
function sectionsOf(
  voices: Engine["voices"],
  currentLabel: string | null,
  bookLabel: string | null,
): [string, Engine["voices"]][] {
  const groups = groupVoicesByLanguage(voices.filter((v) => !v.blend));
  const blends = voices.filter((v) => v.blend);
  const out: [string, Engine["voices"]][] = orderLanguageLabels(Array.from(groups.keys()), currentLabel, bookLabel).map(
    (l) => [l, groups.get(l) ?? []],
  );
  if (blends.length) out.push([BLENDS, blends]);
  return out;
}

/** The voice panel, opened from `PlayerBar` (and, in "choose default"
 * mode, from Settings; see `onSelect`/`selected`). One list per engine:
 * a search box, a chip per language (plus Blends), and every voice with
 * ▶ preview (installed or not, see `previewUrls`) and a favourite star.
 * Favourites, and the voices this book already has audio in, are listed
 * first, across every engine. Click a voice to use it. A voice that isn't downloaded yet
 * has a Download button; clicking it (or the voice) downloads it and then
 * selects it. Deleting voices and making blends stay in `VoiceManager`
 * ("Manage voices…"). With more than one engine, tabs switch between them.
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
  const models = useModelsStore((s) => s.models);
  const setModelEnabled = useModelsStore((s) => s.setEnabled);
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const doc = useReaderStore((s) => s.currentDoc);
  const player = usePlayerOptional();

  const currentEngineId = selected ? selected.engineId : doc?.engine_id ?? null;
  const currentVoiceId = selected ? selected.voiceId : doc?.voice_id ?? null;
  // Voice models that are off aren't offered (ADR 0038), except the one
  // this book or default already uses.
  const engines = useMemo(() => {
    const shown = visibleEngines(allEngines, models);
    const current = allEngines.find((e) => e.id === currentEngineId);
    return current && !shown.includes(current) ? [...shown, current] : shown;
  }, [allEngines, models, currentEngineId]);
  // Only when choosing for the open book (not the Settings default).
  const mismatch = !selected && doc ? languageMismatch(doc, engines) : null;
  const bookLanguage = mismatch?.docLanguage ?? null;
  const hasVoiceForBook =
    !!bookLanguage &&
    engines.some((e) =>
      pickableVoices(e.voices, null).some((v) => sameLanguage(voiceLanguage(v), bookLanguage)),
    );

  const [engineId, setEngineId] = useState<string | null>(
    currentEngineId ?? engines.find(isEngineSelectable)?.id ?? engines[0]?.id ?? null,
  );
  const engine = engines.find((e) => e.id === engineId) ?? engines[0];
  const [managerOpen, setManagerOpen] = useState(false);
  const [downloading, setDownloading] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<{ engineId: string; voiceId: string } | null>(null);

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

  // Read once, when the picker opens; not for the Settings default.
  const docId = selected ? null : doc?.id ?? null;
  const [prepared, setPrepared] = useState<api.PreparedVoice[]>([]);
  useEffect(() => {
    setPrepared([]);
    if (!docId) return;
    let live = true;
    api
      .getPreparedVoices(docId)
      .then((voices) => live && setPrepared(voices))
      .catch(() => {}); // only a hint: the picker works without it
    return () => {
      live = false;
    };
  }, [docId]);
  const isCurrent = (engineId: string, voiceId: string) => engineId === currentEngineId && voiceId === currentVoiceId;
  const showPrepared = prepared.some((p) => !isCurrent(p.engine_id, p.voice_id));

  useEscapeToClose(onClose, { modal: !panel });
  const modalRef = useModalFocus<HTMLDivElement>(".voice-row.selected .voice-row-select", !panel);

  // The panel is the next stop for the keyboard, but it doesn't trap it.
  const panelRef = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (panel) panelRef.current?.focus({ preventScroll: true });
  }, [panel]);

  const { run, error } = useAsyncAction();

  function voiceName(eId: string | null, voiceId: string | null): string {
    if (!eId || !voiceId) return "";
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
    setEngineId(eId);
  }

  /** A downloaded book changing voice is a re-download: ask first. */
  function choose(eId: string, voiceId: string): void {
    const changed = !isCurrent(eId, voiceId);
    if (!changed && panel) return;
    if (changed && !onSelect && doc?.audio_mode === "full") {
      setConfirm({ engineId: eId, voiceId });
      return;
    }
    void apply(eId, voiceId);
  }

  async function downloadThenChoose(eId: string, voiceId: string): Promise<void> {
    setDownloading(`${eId}:${voiceId}`);
    const ok = await run(async () => {
      await api.installVoice(eId, voiceId);
      await loadEngines();
    });
    setDownloading(null);
    if (ok) choose(eId, voiceId);
  }

  async function turnModelOn(eId: string): Promise<void> {
    await run(() => setModelEnabled(eId, true));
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
      busy: downloading === `${eId}:${voice.id}`,
      downloadsBlocked: downloading !== null,
      onChoose: () => choose(eId, voice.id),
      onDownload: () => void downloadThenChoose(eId, voice.id),
    };
  }

  /** A row in a list across voice models: what it offers depends on its
   * model too. */
  function refRow(ref: VoiceRef, note?: string) {
    const r = resolveVoiceRef(ref, allEngines, models, index);
    const about = [note, allEngines.length > 1 || r.state === "model-off" ? r.modelName : null].filter(Boolean).join(" \u00b7 ");
    return (
      <VoiceRow
        key={`${ref.engine_id}:${ref.voice_id}`}
        {...rowProps(ref.engine_id, r.voice)}
        selected={isCurrent(ref.engine_id, ref.voice_id)}
        about={about || undefined}
        state={r.state}
        modelAction={r.state === "model-off" ? modelActionLabel(r) : undefined}
        onModelAction={() => void turnModelOn(ref.engine_id)}
      />
    );
  }

  const selectable = engine ? isEngineSelectable(engine) : false;
  const reason = engine ? availabilityReason(engine) : null;

  const content = (
    <>
        <div className="modal-header">
          <h2>Voice</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><IconClose /></button>
        </div>

        <div className="voice-picker-body">
          {error && <div className="settings-error" role="alert">{error}</div>}
          {mismatch && (
            <p className="settings-note voice-picker-language-note" role="note">
              This book is in {languageName(mismatch.docLanguage)}, but the current voice speaks{" "}
              {mismatch.voiceLabel}.
              {!mismatch.hasVoice
                ? ` No voice speaks ${languageName(mismatch.docLanguage)} yet, so it is read with ${mismatch.voiceLabel} pronunciation.`
                : !hasVoiceForBook &&
                  ` No ${languageName(mismatch.docLanguage)} voice is installed yet: download one below.`}
            </p>
          )}
          {showPrepared && (
            <VoiceGroup title="Already prepared for this book">
              {prepared.map((p) => refRow(p, formatMinutes(p.duration_s)))}
            </VoiceGroup>
          )}
          {favourites.length > 0 && (
            <VoiceGroup title="Favourites">{favourites.map((f) => refRow(f))}</VoiceGroup>
          )}
          {engines.length === 0 && <p className="voice-picker-empty">No engines configured.</p>}
          {engines.length > 1 && (
            <div className="voice-picker-engines" role="tablist" aria-label="Engine">
              {engines.map((e) => (
                <button
                  key={e.id}
                  type="button"
                  role="tab"
                  aria-selected={e.id === engine?.id}
                  className="voice-picker-engine-tab"
                  onClick={() => setEngineId(e.id)}
                >
                  <span className={`status-dot ${e.availability}`} />
                  {e.display_name}
                  {e.id === currentEngineId && <span className="engine-card-current-badge">Current</span>}
                </button>
              ))}
            </div>
          )}
          {engine && (
            <div className={`voice-picker-engine availability-${engine.availability}`}>
              <span className="engine-card-status">
                <span className={`status-dot ${engine.availability}`} />
                {engines.length === 1 && <span className="voice-picker-engine-name">{engine.display_name}</span>}
                {cardStatusText(engine)}
              </span>
              <span className="engine-card-meta">
                {engine.license && <span>{engine.license}</span>}
                <span>{gpuHint(engine)}</span>
                {engine.loaded && engine.device && <span>{engine.device}</span>}
                {engine.loaded && typeof engine.vram_used_mb === "number" && (
                  <span>{Math.round(engine.vram_used_mb)} MB</span>
                )}
              </span>
              {reason && engine.availability !== "loading" && (
                <span className="engine-card-reason" title={reason}>{shortReason(reason)}</span>
              )}
            </div>
          )}
          {engine && selectable && (
            <VoiceList
              key={engine.id}
              engine={engine}
              currentVoiceId={engine.id === currentEngineId ? currentVoiceId : null}
              bookLanguage={bookLanguage}
              rowProps={(voice) => rowProps(engine.id, voice)}
              scrollToCurrent={!showPrepared && favourites.length === 0}
            />
          )}
        </div>

        {confirm ? (
          <div className="voice-picker-confirm" role="alertdialog" aria-label="Download again in the new voice">
            <p>
              {doc?.prepared_at ? "This book is downloaded" : "This book is being downloaded"} in{" "}
              <strong>{voiceName(currentEngineId, currentVoiceId)}</strong>. Switching downloads it again in{" "}
              <strong>{voiceName(confirm.engineId, confirm.voiceId)}</strong>; the{" "}
              {voiceName(currentEngineId, currentVoiceId)} audio is removed once that's complete.
            </p>
            <div className="voice-picker-confirm-actions">
              <button type="button" className="voice-picker-manage" onClick={() => setConfirm(null)}>
                Cancel
              </button>
              <button
                type="button"
                className="settings-save"
                onClick={() => void apply(confirm.engineId, confirm.voiceId)}
              >
                Download in {voiceName(confirm.engineId, confirm.voiceId)}
              </button>
            </div>
          </div>
        ) : (
          engines.some((e) => e.supports_voice_management) && (
            <div className="voice-picker-footer">
              <button type="button" className="voice-picker-manage" onClick={() => setManagerOpen(true)}>
                Manage voices…
              </button>
            </div>
          )
        )}
    </>
  );
  const manager = managerOpen && <VoiceManager onClose={() => setManagerOpen(false)} />;

  if (panel) {
    // Outside the player bar, whose own stacking would trap it.
    return createPortal(
      <>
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
        </section>
        {manager}
      </>,
      document.body,
    );
  }
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        ref={modalRef}
        className="modal voice-picker"
        role="dialog"
        aria-modal="true"
        aria-label="Voice"
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        {content}
      </div>
      {manager}
    </div>
  );
}

/** The docked panel's element id, for the player bar button's `aria-controls`. */
export const VOICE_PANEL_ID = "voice-panel";

/** "12 min", "<1 min", "2 h 5 min". */
export function formatMinutes(seconds: number): string {
  const min = Math.floor(seconds / 60);
  if (min < 1) return "<1 min";
  if (min < 60) return `${min} min`;
  return min % 60 ? `${Math.floor(min / 60)} h ${min % 60} min` : `${min / 60} h`;
}

function modelActionLabel({ model, modelName }: ResolvedVoice): string {
  if (model?.downloaded) return `Turn on ${modelName}`;
  const size = formatSize(model?.download_mb);
  return `Download ${modelName}${size ? ` \u00b7 ${size}` : ""}`;
}

function VoiceGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="voice-picker-section voice-picker-group" role="group" aria-label={title}>
      <div className="voice-picker-section-name" aria-hidden="true">{title}</div>
      {children}
    </div>
  );
}

/** One voice: ▶ sample (if there is one), the voice itself, its favourite
 * star and, when it can't be used yet, what to do about that. */
function VoiceRow({
  voice,
  selected,
  state,
  about,
  hasPreview,
  previewing,
  onTogglePreview,
  favourite,
  onToggleFavourite,
  busy,
  downloadsBlocked,
  onChoose,
  onDownload,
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
  favourite: boolean;
  onToggleFavourite: () => void;
  busy: boolean;
  downloadsBlocked: boolean;
  onChoose: () => void;
  onDownload: () => void;
  modelAction?: string;
  onModelAction?: () => void;
  rowRef?: React.Ref<HTMLDivElement>;
}) {
  const ready = state === "ready";
  const description = about ?? voice.description;
  return (
    <div ref={rowRef} className={`voice-row${selected ? " selected" : ""}${ready ? "" : " not-installed"}`}>
      {hasPreview ? (
        <button
          type="button"
          className="voice-row-preview"
          aria-label={previewing ? `Stop preview of ${voice.name}` : `Preview ${voice.name}`}
          onClick={onTogglePreview}
        >
          {previewing ? <IconStop /> : <IconPlay />}
        </button>
      ) : (
        <span className="voice-row-preview" aria-hidden="true" />
      )}
      <button
        type="button"
        className="voice-row-select"
        aria-current={selected || undefined}
        disabled={busy || !(ready || state === "download")}
        onClick={ready ? onChoose : onDownload}
      >
        {selected && (
          <span className="voice-row-check" aria-hidden="true">
            <IconCheck />
          </span>
        )}
        <span className="voice-row-name">{voice.name}</span>
        {voice.gender && !isGenderRedundant(voice) && <span className="voice-row-gender">{voice.gender}</span>}
        {description && (
          <span className="voice-row-description" title={description}>
            {description}
          </span>
        )}
      </button>
      {state === "download" && (
        <button
          type="button"
          className="voice-manager-action voice-row-download"
          aria-label={`Download ${voice.name}`}
          disabled={downloadsBlocked}
          onClick={onDownload}
        >
          {busy ? "Downloading…" : "Download"}
        </button>
      )}
      {modelAction && (
        <button type="button" className="voice-manager-action voice-row-download" onClick={onModelAction}>
          {modelAction}
        </button>
      )}
      {state === "waiting" && <span className="voice-row-state">Not ready yet</span>}
      {state === "unavailable" && <span className="voice-row-state">Not available</span>}
      <button
        type="button"
        className="voice-row-favourite"
        aria-label={`Favourite ${voice.name}`}
        aria-pressed={favourite}
        title={favourite ? "Remove from favourites" : "Add to favourites"}
        onClick={onToggleFavourite}
      >
        <IconStar on={favourite} />
      </button>
    </div>
  );
}

/** Search box, language chips and the voice rows for one engine. A
 * search looks through every language at once, under section headings. */
function VoiceList({
  engine,
  currentVoiceId,
  bookLanguage,
  rowProps,
  scrollToCurrent,
}: {
  engine: Engine;
  currentVoiceId: string | null;
  /** Set when the open book's language differs from its voice's: that
   * language's chip goes first and starts selected. */
  bookLanguage: string | null;
  rowProps: (voice: Voice) => Omit<Parameters<typeof VoiceRow>[0], "selected" | "state">;
  /** Bring the current voice into view on open (not past the groups above
   * the list). */
  scrollToCurrent: boolean;
}) {
  const voices = listedVoices(engine, currentVoiceId);
  const currentVoice = currentVoiceId != null ? voices.find((v) => v.id === currentVoiceId) : undefined;
  const currentLabel = currentVoice ? (currentVoice.blend ? BLENDS : languageLabelOf(currentVoice)) : null;
  const bookVoice = bookLanguage
    ? voices.find((v) => !v.blend && sameLanguage(voiceLanguage(v), bookLanguage))
    : undefined;
  const bookLabel = bookVoice ? languageLabelOf(bookVoice) : null;
  const sections = sectionsOf(voices, currentLabel === BLENDS ? null : currentLabel, bookLabel);
  const labels = sections.map(([l]) => l);

  const [query, setQuery] = useState("");
  const [chip, setChip] = useState<string | null>(bookLabel ?? currentLabel ?? labels[0] ?? null);
  const activeChip = chip && labels.includes(chip) ? chip : labels[0] ?? null;
  const searching = query.trim() !== "";

  const selectedRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (scrollToCurrent) selectedRef.current?.scrollIntoView?.({ block: "nearest" });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on open only
  }, []);

  const shown: [string, Engine["voices"]][] = searching
    ? sections.map(([l, vs]) => [l, vs.filter((v) => matchesQuery(v, query))] as [string, Engine["voices"]]).filter(([, vs]) => vs.length > 0)
    : sections.filter(([l]) => labels.length <= 1 || l === activeChip);

  function row(voice: Voice) {
    const isSelected = voice.id === currentVoiceId;
    return (
      <VoiceRow
        key={voice.id}
        {...rowProps(voice)}
        selected={isSelected}
        state={voice.installed !== false ? "ready" : "download"}
        rowRef={isSelected ? selectedRef : undefined}
      />
    );
  }

  return (
    <div className="voice-picker-voices">
      {voices.length > 6 && (
        <input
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
            <button
              key={label}
              type="button"
              className="voice-picker-chip"
              aria-pressed={label === activeChip}
              onClick={() => setChip(label)}
            >
              {label}
              <span className="voice-picker-chip-count">{vs.filter((v) => v.installed !== false).length}</span>
            </button>
          ))}
        </div>
      )}
      {voices.length === 0 && <p className="voice-picker-empty">No voices yet.</p>}
      {searching && shown.length === 0 && <p className="voice-picker-empty">No voices match “{query.trim()}”.</p>}
      {shown.map(([label, vs]) => (
        <div key={label} className="voice-picker-section">
          {searching && labels.length > 1 && (
            <div className="voice-picker-section-name">{label}</div>
          )}
          {vs.map(row)}
        </div>
      ))}
    </div>
  );
}
