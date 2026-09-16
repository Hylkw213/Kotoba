import { useEffect, useRef, useState } from "react";
import { useReaderStore } from "../store/reader";
import { usePlayerOptional } from "../player/PlayerContext";
import * as api from "../api/client";
import type { Engine } from "../api/types";
import { AVAILABILITY_LABEL, availabilityReason, gpuHint, isEngineSelectable, shortReason } from "./engineAvailability";
import { VoiceUpload } from "./VoiceUpload";
import { useEscapeToClose } from "../lib/useEscapeToClose";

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

/** A single glyph for the engine card's avatar circle — initials would be
 * nicer for multi-word names, but a lone letter is unambiguous and never
 * wraps (the bug this replaces: the full name wrapping inside a tiny
 * circle, e.g. "Qwen3-\nTTS"). */
function engineInitial(displayName: string): string {
  return displayName.trim().charAt(0).toUpperCase() || "?";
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

/** Orders language-section labels: `currentLabel` (the document's/current
 * voice's language, if any) first, then "American English", then
 * "British English", then everything else alphabetically — per the user
 * feedback that English variants should be their own top-level sections
 * rather than one flat 28-voice list. Exported for
 * `EngineVoicePicker.test.tsx`. */
export function orderLanguageLabels(labels: string[], currentLabel: string | null): string[] {
  function priority(label: string): number {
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

/** Engine + voice picker, opened from `PlayerBar` in place of the old bare
 * `<select>`s (and, in "choose default" mode, from the Settings dialog —
 * see `onSelect`/`selected` below). One card per engine (display name,
 * live availability, GPU-sharing hint, license), expandable to its voice
 * list; an engine whose voices span more than one `language_label` (e.g.
 * Kokoro's American/British/Spanish/...) groups them into collapsible
 * language sections (name + "N voices" count) instead of one flat list —
 * only the section containing the current voice starts expanded. An
 * engine with a single language (or none) renders its voices directly, no
 * section header, as before. Each voice row still shows name, gender,
 * description, `user_uploaded` badge, ▶ preview, delete-if-uploaded;
 * `voice_kind === "reference"` engines also get a `VoiceUpload` panel.
 *
 * By default, selecting a voice calls `PATCH .../settings` via
 * `usePlayer()` for the currently open document — the player itself
 * already keeps `currentSentenceId`/offset across an engine/voice switch
 * (see `PlayerContext.ensurePrefetcherForSettings`), so this component
 * only needs to trigger the switch.
 *
 * Pass `onSelect(engineId, voiceId)` to use this as a plain "choose an
 * engine/voice" picker instead (e.g. the Settings dialog's "default
 * engine/voice" field) — when given, selecting a voice calls `onSelect`
 * instead of touching the open document, and `selected` (rather than
 * `currentDoc.engine_id`/`voice_id`) supplies which engine/voice to mark
 * current (✓ mark, "Current" badge, default-expanded language section).
 * In this "choose default" mode the picker is embedded in `SettingsDialog`,
 * which is mounted from `App.tsx` outside any `PlayerProvider` (that only
 * wraps `Reader.tsx`) — so `player` (via `usePlayerOptional()`) is `null`
 * there, and must never be touched outside the `onSelect`-absent branch
 * below. */
export function EngineVoicePicker({
  onClose,
  onSelect,
  selected,
}: {
  onClose: () => void;
  onSelect?: (engineId: string, voiceId: string) => void;
  selected?: { engineId: string; voiceId: string };
}) {
  const engines = useReaderStore((s) => s.engines);
  const doc = useReaderStore((s) => s.currentDoc);
  const player = usePlayerOptional();

  const currentEngineId = selected ? selected.engineId : doc?.engine_id ?? null;
  const currentVoiceId = selected ? selected.voiceId : doc?.voice_id ?? null;

  const [expandedId, setExpandedId] = useState<string | null>(currentEngineId);
  const [previewKey, setPreviewKey] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  useEscapeToClose(onClose);

  // Without this, closing the picker (unmounting) while a preview clip is
  // playing leaves it audible in the background — nothing else ever calls
  // `pause()` on it once the component that owns it is gone.
  useEffect(() => {
    return () => {
      if (audioRef.current) {
        audioRef.current.pause();
        audioRef.current.src = "";
        audioRef.current = null;
      }
    };
  }, []);

  function togglePreview(engineId: string, voiceId: string): void {
    const key = `${engineId}:${voiceId}`;
    if (!audioRef.current) {
      audioRef.current = new Audio();
      audioRef.current.addEventListener("ended", () => setPreviewKey(null));
    }
    const audio = audioRef.current;
    if (previewKey === key) {
      audio.pause();
      setPreviewKey(null);
      return;
    }
    audio.src = api.enginePreviewUrl(engineId, voiceId);
    void audio.play().catch(() => setPreviewKey(null));
    setPreviewKey(key);
  }

  async function selectVoice(engineId: string, voiceId: string): Promise<void> {
    if (onSelect) {
      onSelect(engineId, voiceId);
    } else if (player) {
      await player.setEngineVoice(engineId, voiceId);
    }
    onClose();
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal voice-picker" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>Engine &amp; voice</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}>
            ×
          </button>
        </div>

        <div className="voice-picker-body">
          {engines.length === 0 && <p className="voice-picker-empty">No engines configured.</p>}
          {engines.map((engine) => (
            <EngineCard
              key={engine.id}
              engine={engine}
              isCurrent={currentEngineId === engine.id}
              currentVoiceId={currentVoiceId}
              expanded={expandedId === engine.id}
              onToggleExpand={() => setExpandedId(expandedId === engine.id ? null : engine.id)}
              previewKey={previewKey}
              onTogglePreview={togglePreview}
              onSelectVoice={selectVoice}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

function EngineCard({
  engine,
  isCurrent,
  currentVoiceId,
  expanded,
  onToggleExpand,
  previewKey,
  onTogglePreview,
  onSelectVoice,
}: {
  engine: Engine;
  isCurrent: boolean;
  currentVoiceId: string | null;
  expanded: boolean;
  onToggleExpand: () => void;
  previewKey: string | null;
  onTogglePreview: (engineId: string, voiceId: string) => void;
  onSelectVoice: (engineId: string, voiceId: string) => Promise<void>;
}) {
  const selectable = isEngineSelectable(engine);
  const reason = availabilityReason(engine);

  return (
    <div
      className={`engine-card availability-${engine.availability}${isCurrent ? " current" : ""}${
        selectable ? "" : " disabled"
      }`}
    >
      <button
        type="button"
        className="engine-card-header"
        disabled={!selectable}
        aria-expanded={expanded}
        onClick={onToggleExpand}
      >
        <span className="engine-card-avatar" aria-hidden="true">
          {engineInitial(engine.display_name)}
        </span>
        <span className="engine-card-name">{engine.display_name}</span>
        <span className="engine-card-status">
          <span className={`status-dot ${engine.availability}`} />
          {cardStatusText(engine)}
        </span>
        {isCurrent && <span className="engine-card-current-badge">Current</span>}
      </button>

      {reason && engine.availability !== "loading" && (
        <div className="engine-card-reason" title={reason}>
          {shortReason(reason)}
        </div>
      )}

      <div className="engine-card-meta">
        {engine.license && <span>{engine.license}</span>}
        <span>{gpuHint(engine)}</span>
        {engine.loaded && engine.device && <span>{engine.device}</span>}
        {engine.loaded && typeof engine.vram_used_mb === "number" && (
          <span>{Math.round(engine.vram_used_mb)} MB</span>
        )}
      </div>

      {expanded && selectable && (
        <div className="engine-card-voices">
          {engine.voices.length === 0 && <p className="voice-picker-empty">No voices yet.</p>}
          <VoiceList
            engine={engine}
            currentVoiceId={isCurrent ? currentVoiceId : null}
            previewKey={previewKey}
            onTogglePreview={onTogglePreview}
            onSelectVoice={onSelectVoice}
          />

          {engine.voice_kind === "reference" && <VoiceUpload engineId={engine.id} />}
        </div>
      )}
    </div>
  );
}

/** Renders `engine.voices` flat (as before) when they're all one language,
 * or as collapsible language sections (name + "N voices" count, current
 * voice's language expanded by default) when they span more than one —
 * see `groupVoicesByLanguage`/`orderLanguageLabels`. */
function VoiceList({
  engine,
  currentVoiceId,
  previewKey,
  onTogglePreview,
  onSelectVoice,
}: {
  engine: Engine;
  currentVoiceId: string | null;
  previewKey: string | null;
  onTogglePreview: (engineId: string, voiceId: string) => void;
  onSelectVoice: (engineId: string, voiceId: string) => Promise<void>;
}) {
  const groups = groupVoicesByLanguage(engine.voices);
  const labels = Array.from(groups.keys());
  const currentVoice =
    currentVoiceId != null ? engine.voices.find((v) => v.id === currentVoiceId) : undefined;
  const currentLabel = currentVoice ? languageLabelOf(currentVoice) : null;
  const ordered = orderLanguageLabels(labels, currentLabel);

  // Always called (rules of hooks) even on the single-language flat-list
  // path below, where it's simply unused — `labels.length` can change
  // across renders (e.g. a poll tick adds a first non-English voice) and
  // hooks must run in the same order every render regardless.
  const [expandedLabel, setExpandedLabel] = useState<string | null>(currentLabel ?? ordered[0] ?? null);

  function voiceRow(voice: Engine["voices"][number]) {
    return (
      <VoiceRow
        key={voice.id}
        engineId={engine.id}
        voice={voice}
        selected={currentVoiceId === voice.id}
        previewing={previewKey === `${engine.id}:${voice.id}`}
        onPreview={() => onTogglePreview(engine.id, voice.id)}
        onSelect={() => void onSelectVoice(engine.id, voice.id)}
      />
    );
  }

  if (labels.length <= 1) {
    return <>{engine.voices.map(voiceRow)}</>;
  }

  return (
    <>
      {ordered.map((label) => {
        const voices = groups.get(label) ?? [];
        const isOpen = expandedLabel === label;
        return (
          <div key={label} className="voice-language-section">
            <button
              type="button"
              className="voice-language-header"
              aria-expanded={isOpen}
              onClick={() => setExpandedLabel(isOpen ? null : label)}
            >
              <span className="voice-language-caret" aria-hidden="true">
                {isOpen ? "▾" : "▸"}
              </span>
              <span className="voice-language-name">{label}</span>
              <span className="voice-language-count">
                {voices.length} voice{voices.length === 1 ? "" : "s"}
              </span>
            </button>
            {isOpen && <div className="voice-language-voices">{voices.map(voiceRow)}</div>}
          </div>
        );
      })}
    </>
  );
}

function VoiceRow({
  engineId,
  voice,
  selected,
  previewing,
  onPreview,
  onSelect,
}: {
  engineId: string;
  voice: Engine["voices"][number];
  selected: boolean;
  previewing: boolean;
  onPreview: () => void;
  onSelect: () => void;
}) {
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  async function doDelete(): Promise<void> {
    setDeleting(true);
    setDeleteError(null);
    try {
      await api.deleteVoice(engineId, voice.id);
      await loadEngines();
    } catch (err) {
      setDeleteError(String(err));
    } finally {
      setDeleting(false);
      setConfirmingDelete(false);
    }
  }

  return (
    <div className={`voice-row${selected ? " selected" : ""}`}>
      <button
        type="button"
        className="voice-row-preview"
        aria-label={`Preview ${voice.name}`}
        onClick={onPreview}
      >
        {previewing ? "■" : "▶"}
      </button>
      <button type="button" className="voice-row-select" onClick={onSelect}>
        {selected && (
          <span className="voice-row-check" aria-hidden="true">
            ✓
          </span>
        )}
        <span className="voice-row-name">{voice.name}</span>
        {voice.gender && !isGenderRedundant(voice) && <span className="voice-row-gender">{voice.gender}</span>}
        {voice.user_uploaded && <span className="voice-badge">uploaded</span>}
        {voice.description && (
          <span className="voice-row-description" title={voice.description}>
            {voice.description}
          </span>
        )}
      </button>
      {voice.user_uploaded &&
        (confirmingDelete ? (
          <span className="voice-row-confirm">
            Delete?
            <button type="button" disabled={deleting} onClick={() => void doDelete()}>
              Yes
            </button>
            <button type="button" disabled={deleting} onClick={() => setConfirmingDelete(false)}>
              No
            </button>
          </span>
        ) : (
          <button
            type="button"
            className="voice-row-delete"
            aria-label={`Delete ${voice.name}`}
            onClick={() => setConfirmingDelete(true)}
          >
            🗑
          </button>
        ))}
      {deleteError && <span className="voice-row-error">{deleteError}</span>}
    </div>
  );
}
