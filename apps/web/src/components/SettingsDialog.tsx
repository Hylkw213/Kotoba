import { useEffect, useState } from "react";
import * as api from "../api/client";
import { useReaderStore } from "../store/reader";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { getDesktopBridge } from "../lib/desktop";
import {
  loadStoredScreenOverlay,
  storeScreenOverlay,
} from "../lib/screenOverlay";
import { EngineVoicePicker } from "./EngineVoicePicker";
import { VoiceManager } from "./VoiceManager";
import { VoiceModelsSetting } from "./VoiceModelsSetting";
import { useModelsStore } from "../store/models";
import { StorageAudioList } from "./StorageAudioList";
import { MAX_ENGINES, parseParallel, poolStatusLine } from "./enginePool";
import { useEnginePool } from "../lib/useEnginePool";
import {
  IconBook,
  IconChip,
  IconFolder,
  IconNavStats,
  IconNavAppearance,
  IconNavBackup,
  IconNavUpdates,
  IconTextCleanup,
  IconVoices,
} from "./icons";
import { StatsTab } from "./StatsTab";
import { ComputeDeviceSetting } from "./ComputeDeviceSetting";
import { AppearanceSetting } from "./AppearanceSetting";
import { UpdatesSetting } from "./UpdatesSetting";
import { BackupSetting } from "./BackupSetting";
import type { GpuStatus, PreferredVoices, SettingsUpdate } from "../api/types";
import { languageVoiceRows } from "../lib/language";
import { formatSpeedValue, speedSteps } from "../player/constants";
import {
  SKIP_INTERVAL_OPTIONS,
  skipBackS,
  skipForwardS,
} from "../player/skipIntervals";
import {
  QUEUE_SPEED_STAT_OPTIONS,
  type QueueSpeedStat,
  loadQueueSpeedStat,
  storeQueueSpeedStat,
} from "../lib/queueSpeedStat";
import "../settings.css";
import { IconClose } from "./modalIcons";

// How often the GPU section polls `GET /api/gpu` while the dialog is open
// (stops the instant it unmounts -- see the `useEffect` cleanup below).
const GPU_POLL_INTERVAL_MS = 3000;

/** `gpu.engines` is keyed by engine id, not display name -- looks up the
 * catalog entry for a human label in the budget bar's segment tooltips,
 * falling back to the id itself for an engine that's since vanished from
 * the catalog (shouldn't happen in practice, but a bar segment should
 * never crash over it). */
function engineLabel(
  engines: { id: string; display_name: string }[],
  id: string,
): string {
  return engines.find((e) => e.id === id)?.display_name ?? id;
}

/** "3.7 GB" for the video memory meter. */
function formatGb(mb: number): string {
  return `${(mb / 1024).toFixed(1)} GB`;
}

/** Speed options for the "Default speed" `<select>`: the full player range
 * (0.5-3.5 in 0.05 steps, same as `SettingsUpdate.default_speed` accepts). */
const SPEED_OPTIONS = speedSteps();

// `settings.opus_bitrate_kbps` choices (api: models.OpusBitrate).
const AUDIO_QUALITY_OPTIONS = [
  { kbps: 16, label: "Smallest files (16 kbps)" },
  { kbps: 24, label: "Small files (24 kbps, default)" },
  { kbps: 32, label: "Balanced (32 kbps)" },
  { kbps: 48, label: "Best (48 kbps)" },
] as const;

type CategoryId =
  | "voices"
  | "performance"
  | "library"
  | "reading"
  | "cleanup"
  | "storage"
  | "stats"
  | "appearance"
  | "backup"
  | "updates";

/** The Performance subtitle where the engine can only run on the CPU. */
const CPU_ONLY_PERFORMANCE_SUBTITLE =
  "Where the speech engine runs, and how books are prepared.";

const CATEGORIES: Array<{
  id: CategoryId;
  label: string;
  title: string;
  subtitle: string;
  Icon: (props: { className?: string }) => React.ReactElement;
}> = [
  {
    id: "voices",
    label: "Voices",
    title: "Voices",
    subtitle: "Voice models to read with, and the voices they offer.",
    Icon: IconVoices,
  },
  {
    id: "performance",
    label: "Performance",
    title: "Performance",
    subtitle: "How much of your GPU and video memory Kotoba may use.",
    Icon: IconChip,
  },
  {
    id: "library",
    label: "Library",
    title: "Library",
    subtitle: "Where your books come from and what happens to uploads.",
    Icon: IconFolder,
  },
  {
    id: "reading",
    label: "Reading defaults",
    title: "Reading defaults",
    subtitle:
      "Applied to newly uploaded books. Change a book's own voice and speed from the player bar.",
    Icon: IconBook,
  },
  {
    id: "cleanup",
    label: "Text cleanup",
    title: "Text cleanup",
    subtitle: "What gets left out when a book is read aloud.",
    Icon: IconTextCleanup,
  },
  {
    id: "storage",
    label: "Storage",
    title: "Storage",
    subtitle: "The audio kept on this computer, and how long it stays.",
    Icon: IconFolder,
  },
  {
    id: "stats",
    label: "Listening stats",
    title: "Listening stats",
    subtitle: "How much you listened, per day and per book.",
    Icon: IconNavStats,
  },
  {
    id: "appearance",
    label: "Appearance",
    title: "Appearance",
    subtitle: "Light or dark. Text size and font are under Aa in an open book.",
    Icon: IconNavAppearance,
  },
  {
    id: "backup",
    label: "Backup",
    title: "Backup",
    subtitle: "Keep a copy of your library, or move it to another computer.",
    Icon: IconNavBackup,
  },
  {
    id: "updates",
    label: "Updates",
    title: "Updates",
    subtitle: "Find out when there's a new version of Kotoba.",
    Icon: IconNavUpdates,
  },
];

// Remembered for the rest of the session (module state, not persisted).
let lastCategory: CategoryId = "performance";

/** A labelled setting row: label + muted description on the left, control
 * on the right. */
export function SettingItem({
  label,
  description,
  htmlFor,
  stacked = false,
  status,
  children,
}: {
  label: string;
  description?: string;
  htmlFor?: string;
  /** A live line under the description (what the setting is doing now). */
  status?: { id: string; text: string };
  /** Control goes under the text instead of beside it (wide controls). */
  stacked?: boolean;
  children?: React.ReactNode;
}) {
  return (
    <div className={`settings-item${stacked ? " settings-item-stacked" : ""}`}>
      <div className="settings-item-text">
        {htmlFor ? (
          <label className="settings-label" htmlFor={htmlFor}>
            {label}
          </label>
        ) : (
          <span className="settings-label">{label}</span>
        )}
        {description && <p className="settings-desc">{description}</p>}
        {status && (
          <p className="settings-status" id={status.id} role="status">
            {status.text}
          </p>
        )}
      </div>
      {children && <div className="settings-item-control">{children}</div>}
    </div>
  );
}

export function SettingsGroup({
  title,
  id,
  children,
}: {
  title?: string;
  id?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="settings-group" id={id}>
      {title && <h4 className="settings-group-title">{title}</h4>}
      <div className="settings-group-body">{children}</div>
    </section>
  );
}

export function Switch({
  id,
  checked,
  disabled,
  onChange,
}: {
  id: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <span className="settings-switch">
      <input
        id={id}
        type="checkbox"
        role="switch"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="settings-switch-track" aria-hidden="true" />
    </span>
  );
}

interface SettingsDraft {
  engine_id: string;
  voice_id: string;
  speed: number;
  skip_captions: boolean;
  skip_footnotes: boolean;
  skip_tables: boolean;
  skip_front_matter: boolean;
  skip_references: boolean;
  ephemeral: boolean;
  preferred_voices: PreferredVoices;
}

/** App-level "Settings" dialog (⚙ button in the sidebar header, see
 * `App.tsx`) — edits the defaults applied to NEWLY uploaded documents
 * (`GET`/`PUT /api/settings`, `store/reader.ts`'s `settings`/`loadSettings`/
 * `saveSettings`). Existing documents keep whatever settings they already
 * have; this dialog never touches them.
 *
 * The voice field re-uses `EngineVoicePicker` in its "choose" mode
 * (`onSelect`/`selected`, rather than the default mode that PATCHes the
 * currently open document) — opened as a second, nested overlay so its own
 * card/voice-list UI doesn't need duplicating here.
 */
export function SettingsDialog({
  onClose,
  onOpenBook,
  initialCategory,
  scrollTo,
}: {
  onClose: () => void;
  /** Open on this category instead of the last-used one. */
  initialCategory?: CategoryId;
  /** Element id to scroll into view once the category has rendered. */
  scrollTo?: string;
  /** A book title clicked in the stats pane: close Settings and open it. */
  onOpenBook?: (docId: string) => void;
}) {
  const settings = useReaderStore((s) => s.settings);
  const engines = useReaderStore((s) => s.engines);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const loadLibrary = useReaderStore((s) => s.loadLibrary);

  const [draft, setDraft] = useState<SettingsDraft | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [voiceManagerOpen, setVoiceManagerOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [storageSaving, setStorageSaving] = useState(false);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [retentionDraft, setRetentionDraft] = useState<string | null>(null);
  const [category, setCategoryState] = useState<CategoryId>(
    initialCategory ?? lastCategory,
  );
  function setCategory(id: CategoryId): void {
    lastCategory = id;
    setCategoryState(id);
  }

  useEffect(() => {
    if (initialCategory && scrollTo && settings) {
      document.getElementById(scrollTo)?.scrollIntoView?.({ block: "start" });
    }
    // Once, when the settings first load (the group isn't rendered before).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [!!settings]);

  // Global "skip photo credits" applies immediately (like the GPU mode):
  // it isn't a new-document default, so it bypasses the Save button.
  const [creditsSaving, setCreditsSaving] = useState(false);
  const [creditsError, setCreditsError] = useState<string | null>(null);
  const [startSaving, setStartSaving] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [rewindSaving, setRewindSaving] = useState(false);
  const [rewindError, setRewindError] = useState<string | null>(null);
  const [skipSaving, setSkipSaving] = useState(false);
  const [skipError, setSkipError] = useState<string | null>(null);

  // `GET /api/gpu`'s live budget numbers (`EngineManager.vram_status`) --
  // polled only while this dialog is mounted, per the plan's "while open"
  // brief; `vram_reserve_mb` is a live switch with its own saving/error
  // state and its own local draft so
  // typing doesn't fight the poll's periodic `settings` refresh.
  const [parallelSaving, setParallelSaving] = useState(false);
  const [parallelDraft, setParallelDraft] = useState<string | null>(null);
  const pool = useEnginePool();
  const [parallelError, setParallelError] = useState<string | null>(null);
  const [gpuStatus, setGpuStatus] = useState<GpuStatus | null>(null);
  const [reserveDraft, setReserveDraft] = useState<number | null>(null);
  const [reserveSaving, setReserveSaving] = useState(false);
  const [reserveError, setReserveError] = useState<string | null>(null);

  // Library folder path -- another live switch, same shape/pattern as
  // `reserveDraft` above (seed once, commit on blur, own saving/error
  // state, independent of the per-document-default Save button): `null`
  // sentinel means "not yet seeded from `settings`" (distinct from the
  // valid, seeded value `""` for an unconfigured library).
  const [libraryPathDraft, setLibraryPathDraft] = useState<string | null>(null);
  const [librarySaving, setLibrarySaving] = useState(false);
  const [libraryError, setLibraryError] = useState<string | null>(null);

  // `undefined` in a plain browser -- swaps the free-text path input below
  // for a native folder-picker button (browsers can't reveal absolute
  // paths, so there's nothing to pick there).
  const desktop = getDesktopBridge();
  const [overlayOn, setOverlayOn] = useState(loadStoredScreenOverlay);
  const [speedStat, setSpeedStat] =
    useState<QueueSpeedStat>(loadQueueSpeedStat);
  // A desktop platform that offers no GPU (Windows, ADR 0037) always runs
  // one engine on the CPU, so the GPU/video-memory controls do nothing there.
  const [cpuOnlyPlatform, setCpuOnlyPlatform] = useState(false);
  useEffect(() => {
    const compute = desktop?.compute;
    if (!compute) return;
    let cancelled = false;
    compute
      .get()
      .then((info) => {
        if (!cancelled)
          setCpuOnlyPlatform(
            !info.choices.some((c) => c === "cuda" || c === "rocm"),
          );
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [desktop]);

  useEscapeToClose(onClose);

  useEffect(() => {
    let cancelled = false;
    async function poll(): Promise<void> {
      try {
        const status = await api.getGpuStatus();
        if (!cancelled) setGpuStatus(status);
      } catch {
        // Transient fetch failure -- keep the last known reading; the next
        // tick retries on its own.
      }
    }
    void poll();
    const id = window.setInterval(() => void poll(), GPU_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  // Fetch once on open if the store hasn't loaded settings yet (a repeat
  // open within the same session reuses the cached value instead of
  // re-fetching every time).
  useEffect(() => {
    if (!settings) void loadSettings();
  }, [settings, loadSettings]);

  // Seeds the local draft from the fetched settings exactly once (not on
  // every `settings` change) -- `saveSettings` itself replaces `settings`
  // with the server's response after a successful save, which would
  // otherwise blow away in-progress edits the user hasn't saved yet.
  useEffect(() => {
    if (settings && !draft) {
      setDraft({
        engine_id: settings.default_engine_id,
        voice_id: settings.default_voice_id,
        speed: settings.default_speed,
        skip_captions: settings.default_skip_captions,
        skip_footnotes: settings.default_skip_footnotes,
        skip_tables: settings.default_skip_tables,
        skip_front_matter: settings.default_skip_front_matter,
        skip_references: settings.default_skip_references,
        ephemeral: settings.default_ephemeral ?? false,
        preferred_voices: settings.preferred_voices ?? {},
      });
    }
  }, [settings, draft]);

  // Same "seed once, never clobber an in-progress edit" rule as `draft`
  // above -- `saveSettings`'s response would otherwise reset the input
  // mid-typing every time the GPU poll happens to land right after.
  useEffect(() => {
    if (settings && reserveDraft === null)
      setReserveDraft(settings.vram_reserve_mb);
  }, [settings, reserveDraft]);

  useEffect(() => {
    if (settings && parallelDraft === null)
      setParallelDraft(
        settings.parallel_prepare == null
          ? ""
          : String(settings.parallel_prepare),
      );
  }, [settings, parallelDraft]);

  useEffect(() => {
    if (settings && libraryPathDraft === null) {
      setLibraryPathDraft(settings.library_folder_path ?? "");
    }
  }, [settings, libraryPathDraft]);

  async function handleLibraryPathCommit(value: string): Promise<void> {
    if (!settings || librarySaving) return;
    const current = settings.library_folder_path ?? "";
    if (value === current) return;
    setLibrarySaving(true);
    setLibraryError(null);
    try {
      await saveSettings({ library_folder_path: value });
      if (value !== "") {
        // A newly configured (or changed) folder is auto-imported right
        // away rather than waiting for the user to find the "Rescan
        // folder" button in the Library tab -- best-effort: a sync
        // failure here (e.g. a transient fs error) doesn't fail the path
        // save itself, since the Library tab's own Rescan button covers
        // retrying.
        try {
          await api.syncLibrary();
        } catch {
          // ignore -- see comment above
        }
        await loadLibrary();
      }
    } catch (err) {
      setLibraryError(String(err));
    } finally {
      setLibrarySaving(false);
    }
  }

  // Desktop-only: native folder dialog in place of typing a path. Commits
  // through the same `handleLibraryPathCommit` the text input uses, so
  // saving/error/auto-sync behavior is identical either way.
  async function handlePickLibraryFolder(): Promise<void> {
    if (!desktop || librarySaving) return;
    const chosen = await desktop.pickFolder(libraryPathDraft || undefined);
    if (chosen === null) return; // cancelled -- leave the current path alone
    setLibraryPathDraft(chosen);
    await handleLibraryPathCommit(chosen);
  }

  function handleClearLibraryFolder(): void {
    if (librarySaving) return;
    setLibraryPathDraft("");
    void handleLibraryPathCommit("");
  }

  async function handleReserveCommit(mb: number): Promise<void> {
    if (!settings || reserveSaving || mb === settings.vram_reserve_mb) return;
    setReserveSaving(true);
    setReserveError(null);
    try {
      await saveSettings({ vram_reserve_mb: mb });
    } catch (err) {
      setReserveError(String(err));
    } finally {
      setReserveSaving(false);
    }
  }

  const engine = engines.find((e) => e.id === draft?.engine_id);
  const voice = engine?.voices.find((v) => v.id === draft?.voice_id);
  const voiceSummary = draft
    ? engine
      ? `${engine.display_name} · ${voice?.name ?? draft.voice_id}`
      : `${draft.engine_id} · ${draft.voice_id}`
    : "";

  async function handleSkipCreditsChange(value: boolean): Promise<void> {
    if (creditsSaving) return;
    setCreditsSaving(true);
    setCreditsError(null);
    try {
      await saveSettings({ skip_credits: value });
    } catch (err) {
      setCreditsError(String(err));
    } finally {
      setCreditsSaving(false);
    }
  }

  // Empty = no limit (saved as null). Typed values must be whole numbers
  // 1-24; anything else is rejected here without a request.
  const parallelInvalid =
    parallelDraft != null &&
    parallelDraft.trim() !== "" &&
    parseParallel(parallelDraft) === "invalid";

  async function handleParallelCommit(text: string): Promise<void> {
    if (!settings || parallelSaving) return;
    const parsed = parseParallel(text);
    if (parsed === "invalid") {
      setParallelError(
        `Enter a whole number from 1 to ${MAX_ENGINES}, or leave it empty for no limit.`,
      );
      return;
    }
    if (parsed === (settings.parallel_prepare ?? null)) return;
    setParallelSaving(true);
    setParallelError(null);
    try {
      await saveSettings({ parallel_prepare: parsed });
    } catch (err) {
      setParallelError(String(err));
    } finally {
      setParallelSaving(false);
    }
  }

  async function handleSkipChange(
    field: "skip_back_s" | "skip_forward_s",
    value: number,
  ): Promise<void> {
    if (skipSaving) return;
    setSkipSaving(true);
    setSkipError(null);
    try {
      await saveSettings({ [field]: value });
    } catch (err) {
      setSkipError(String(err));
    } finally {
      setSkipSaving(false);
    }
  }

  async function handleAutoRewindChange(value: boolean): Promise<void> {
    if (rewindSaving) return;
    setRewindSaving(true);
    setRewindError(null);
    try {
      await saveSettings({ auto_rewind: value });
    } catch (err) {
      setRewindError(String(err));
    } finally {
      setRewindSaving(false);
    }
  }

  async function handleStartAtBodyChange(value: boolean): Promise<void> {
    if (startSaving) return;
    setStartSaving(true);
    setStartError(null);
    try {
      // The store refetches documents (start_sentence_id depends on this).
      await saveSettings({ start_at_body: value });
    } catch (err) {
      setStartError(String(err));
    } finally {
      setStartSaving(false);
    }
  }

  async function handleStorageChange(update: SettingsUpdate): Promise<void> {
    if (storageSaving) return;
    setStorageSaving(true);
    setStorageError(null);
    try {
      await saveSettings(update);
    } catch (err) {
      setStorageError(String(err));
    } finally {
      setStorageSaving(false);
    }
  }

  const hasVoiceManagement = engines.some((e) => e.supports_voice_management);
  const hasVoiceModels = useModelsStore((s) => s.models.some((m) => m.optional));
  const visibleCategories = CATEGORIES.filter(
    (c) =>
      (c.id !== "voices" || hasVoiceManagement || hasVoiceModels) &&
      (c.id !== "appearance" || desktop?.theme) &&
      (c.id !== "backup" || desktop?.backup) &&
      (c.id !== "updates" || desktop?.updates),
  );
  const active =
    visibleCategories.find((c) => c.id === category) ?? visibleCategories[0];

  async function handleSave(): Promise<void> {
    if (!draft) return;
    setSaving(true);
    setError(null);
    try {
      await saveSettings({
        default_engine_id: draft.engine_id,
        default_voice_id: draft.voice_id,
        default_speed: draft.speed,
        default_skip_captions: draft.skip_captions,
        default_skip_footnotes: draft.skip_footnotes,
        default_skip_tables: draft.skip_tables,
        default_skip_front_matter: draft.skip_front_matter,
        default_skip_references: draft.skip_references,
        default_ephemeral: draft.ephemeral,
        preferred_voices: draft.preferred_voices,
      });
      onClose();
    } catch (err) {
      setError(String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <>
      <div className="modal-overlay" onClick={onClose}>
        <div
          className="modal settings-dialog"
          role="dialog"
          aria-label="Settings"
          onClick={(e) => e.stopPropagation()}
        >
          <div className="modal-header">
            <h2>Settings</h2>
            <button
              className="modal-close"
              aria-label="Close"
              onClick={onClose}
            >
              <IconClose />
            </button>
          </div>

          <div className="settings-layout">
            <nav
              className="settings-nav"
              role="tablist"
              aria-orientation="vertical"
              aria-label="Settings categories"
            >
              {visibleCategories.map(({ id, label, Icon }) => (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  id={`settings-tab-${id}`}
                  aria-selected={active.id === id}
                  aria-controls="settings-panel"
                  className={`settings-nav-item${active.id === id ? " active" : ""}`}
                  onClick={() => setCategory(id)}
                >
                  <Icon className="settings-nav-icon" />
                  <span>{label}</span>
                </button>
              ))}
            </nav>

            <div
              className="settings-pane"
              role="tabpanel"
              id="settings-panel"
              aria-labelledby={`settings-tab-${active.id}`}
            >
              <h3 className="settings-pane-title">{active.title}</h3>
              <p className="settings-pane-subtitle">
                {active.id === "performance" && cpuOnlyPlatform
                  ? CPU_ONLY_PERFORMANCE_SUBTITLE
                  : active.subtitle}
              </p>

              {active.id === "voices" && hasVoiceModels && (
                <SettingsGroup title="Voice models" id="settings-voice-models">
                  <VoiceModelsSetting />
                </SettingsGroup>
              )}
              {active.id === "voices" && hasVoiceManagement && (
                <SettingsGroup>
                  <SettingItem
                    label="Voice library"
                    description="Download, delete and blend voices."
                  >
                    <button
                      type="button"
                      className="settings-voice-button"
                      onClick={() => setVoiceManagerOpen(true)}
                    >
                      Manage voices…
                    </button>
                  </SettingItem>
                </SettingsGroup>
              )}

              {active.id === "performance" &&
                (!settings ? (
                  <p className="settings-loading">Loading…</p>
                ) : (
                  <>
                    {desktop?.compute && (
                      <SettingsGroup title="Speech engine">
                        <SettingItem
                          label="Speech engine runs on"
                          description="Which part of your computer runs the speech engine. The CPU works everywhere, just slower."
                          htmlFor="settings-compute-device"
                          stacked
                        >
                          <ComputeDeviceSetting bridge={desktop.compute} />
                        </SettingItem>
                      </SettingsGroup>
                    )}
                    <SettingsGroup
                      title="Preparing books"
                      id="settings-preparing-books"
                    >
                      {cpuOnlyPlatform ? (
                        <p
                          className="settings-status"
                          id="settings-cpu-only-note"
                        >
                          On Windows, Kotoba prepares books with one engine on
                          the CPU, so there is nothing to tune here yet.
                        </p>
                      ) : (
                        <>
                          <SettingItem
                            label="Engines per book"
                            description="Kotoba prepares one book at a time. Left on Automatic, it adds engines to that book whenever there's video memory to spare, so the book is ready sooner, and gives them back as soon as another app — a game, say — needs the memory. Enter a number to always use exactly that many."
                            htmlFor="settings-parallel-prepare"
                            status={{
                              id: "settings-pool-status",
                              text: poolStatusLine(pool),
                            }}
                          >
                            <span className="settings-gpu-reserve-input-group">
                              <input
                                id="settings-parallel-prepare"
                                type="number"
                                className="settings-vram-reserve-input"
                                min={1}
                                max={MAX_ENGINES}
                                step={1}
                                placeholder="Automatic"
                                aria-label="Engines per book (empty for automatic)"
                                aria-invalid={parallelInvalid}
                                aria-describedby="settings-pool-status"
                                value={parallelDraft ?? ""}
                                disabled={parallelSaving}
                                onChange={(e) => {
                                  setParallelDraft(e.target.value);
                                  setParallelError(null);
                                }}
                                onBlur={() => {
                                  if (parallelDraft != null)
                                    void handleParallelCommit(parallelDraft);
                                }}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter")
                                    (e.target as HTMLInputElement).blur();
                                }}
                              />
                              <span className="settings-gpu-reserve-unit">
                                engines
                              </span>
                            </span>
                          </SettingItem>
                          {parallelError && (
                            <div className="settings-error">
                              {parallelError}
                            </div>
                          )}
                          <SettingItem
                            label="Learn how many engines fit"
                            description="Remembers how many engines held at once before, so Kotoba gets back there quickly. It keeps only that number and how much video memory other apps used, never which apps. Turning this off deletes it."
                            htmlFor="settings-learn-pool"
                          >
                            <Switch
                              id="settings-learn-pool"
                              checked={settings.learn_pool_size ?? true}
                              onChange={(v) =>
                                void saveSettings({ learn_pool_size: v })
                              }
                            />
                          </SettingItem>
                          <SettingItem
                            label="Video memory to keep free"
                            description="Kotoba backs off when free video memory drops below this, leaving room for other apps."
                            htmlFor="settings-vram-reserve"
                          >
                            <span className="settings-gpu-reserve-input-group">
                              <input
                                id="settings-vram-reserve"
                                type="number"
                                className="settings-vram-reserve-input"
                                min={0}
                                max={24000}
                                step={256}
                                value={reserveDraft ?? ""}
                                disabled={reserveSaving}
                                onChange={(e) =>
                                  setReserveDraft(
                                    e.target.value === ""
                                      ? null
                                      : Number(e.target.value),
                                  )
                                }
                                onBlur={() => {
                                  if (reserveDraft != null)
                                    void handleReserveCommit(reserveDraft);
                                }}
                                onKeyDown={(e) => {
                                  if (e.key === "Enter")
                                    (e.target as HTMLInputElement).blur();
                                }}
                              />
                              <span className="settings-gpu-reserve-unit">
                                MB
                              </span>
                            </span>
                          </SettingItem>
                          {reserveError && (
                            <div className="settings-error">{reserveError}</div>
                          )}
                        </>
                      )}
                      <SettingItem
                        label="Show speed"
                        description="Shows how fast the book is being prepared on the Queue page."
                        htmlFor="settings-queue-speed"
                      >
                        <select
                          id="settings-queue-speed"
                          className="settings-speed-select"
                          value={speedStat}
                          onChange={(e) => {
                            const v = e.target.value as QueueSpeedStat;
                            setSpeedStat(v);
                            storeQueueSpeedStat(v);
                          }}
                        >
                          {QUEUE_SPEED_STAT_OPTIONS.map((o) => (
                            <option key={o.value} value={o.value}>
                              {o.label}
                            </option>
                          ))}
                        </select>
                      </SettingItem>
                    </SettingsGroup>
                    <SettingsGroup title="Video memory">
                      {gpuStatus && !gpuStatus.available && (
                        <p className="settings-gpu-budget-unavailable">
                          VRAM info isn't available on this host — the governor
                          is disabled; synthesis is never blocked or unloaded
                          for VRAM.
                        </p>
                      )}

                      {gpuStatus?.available &&
                        gpuStatus.total_mb &&
                        (() => {
                          const total = gpuStatus.total_mb;
                          const kotobaMb = Object.values(
                            gpuStatus.engines,
                          ).reduce((a, b) => a + b, 0);
                          const pct = (mb: number) =>
                            `${Math.min(100, Math.max(0, (mb / total) * 100))}%`;
                          return (
                            <div className="settings-gpu-budget">
                              <div className="settings-gpu-budget-head">
                                <span>
                                  {formatGb(gpuStatus.used_mb ?? 0)} of{" "}
                                  {formatGb(total)} in use
                                </span>
                                {gpuStatus.pressure && (
                                  <span className="settings-gpu-budget-pressure">
                                    Short on video memory
                                  </span>
                                )}
                              </div>
                              <div
                                className="settings-gpu-budget-bar"
                                role="img"
                                aria-label={`${Math.round(gpuStatus.used_mb ?? 0)} of ${Math.round(
                                  total,
                                )} MB video memory in use; ${Math.round(gpuStatus.reserve_mb)} MB kept free`}
                              >
                                {Object.entries(gpuStatus.engines).map(
                                  ([id, mb]) => (
                                    <span
                                      key={id}
                                      className="settings-gpu-budget-seg settings-gpu-budget-seg-engine"
                                      style={{ width: pct(mb) }}
                                      title={`${engineLabel(engines, id)}: ${Math.round(mb)} MB`}
                                    />
                                  ),
                                )}
                                {gpuStatus.others_mb != null &&
                                  gpuStatus.others_mb > 0 && (
                                    <span
                                      className="settings-gpu-budget-seg settings-gpu-budget-seg-others"
                                      style={{
                                        width: pct(gpuStatus.others_mb),
                                      }}
                                      title={`Other apps: ${Math.round(gpuStatus.others_mb)} MB`}
                                    />
                                  )}
                                <span
                                  className="settings-gpu-budget-reserve-marker"
                                  style={{
                                    left: pct(total - gpuStatus.reserve_mb),
                                  }}
                                  title={`Kept free: ${gpuStatus.reserve_mb} MB`}
                                />
                              </div>
                              <ul className="settings-gpu-budget-legend">
                                <li>
                                  <span
                                    className="settings-gpu-swatch settings-gpu-swatch-engine"
                                    aria-hidden="true"
                                  />
                                  Kotoba{" "}
                                  <span className="settings-gpu-budget-num">
                                    {formatGb(kotobaMb)}
                                  </span>
                                </li>
                                <li>
                                  <span
                                    className="settings-gpu-swatch settings-gpu-swatch-others"
                                    aria-hidden="true"
                                  />
                                  Other apps{" "}
                                  <span className="settings-gpu-budget-num">
                                    {formatGb(gpuStatus.others_mb ?? 0)}
                                  </span>
                                </li>
                                <li>
                                  <span
                                    className="settings-gpu-swatch settings-gpu-swatch-reserve"
                                    aria-hidden="true"
                                  />
                                  Kept free{" "}
                                  <span className="settings-gpu-budget-num">
                                    {formatGb(gpuStatus.reserve_mb)}
                                  </span>
                                </li>
                              </ul>
                            </div>
                          );
                        })()}
                    </SettingsGroup>
                  </>
                ))}

              {active.id === "library" &&
                (!settings ? (
                  <p className="settings-loading">Loading…</p>
                ) : (
                  <>
                    <SettingsGroup title="Library folder">
                      {desktop ? (
                        <div className="settings-library-block">
                          <span className="settings-label">
                            Library folder path
                          </span>
                          <div className="settings-library-path-desktop">
                            <span className="settings-library-path-display">
                              {libraryPathDraft || "Not set"}
                            </span>
                            <button
                              type="button"
                              className="settings-library-choose-button"
                              disabled={librarySaving}
                              onClick={() => void handlePickLibraryFolder()}
                            >
                              Choose folder…
                            </button>
                            {libraryPathDraft && (
                              <button
                                type="button"
                                className="settings-library-clear-button"
                                disabled={librarySaving}
                                onClick={handleClearLibraryFolder}
                              >
                                Clear
                              </button>
                            )}
                          </div>
                          <p className="settings-library-caption">
                            A folder of books (PDF, EPUB, MOBI, Word, text, Markdown), auto-imported into the
                            Library tab. Must be inside your home folder.
                          </p>
                        </div>
                      ) : (
                        <div className="settings-library-block">
                          <label
                            className="settings-label"
                            htmlFor="settings-library-path"
                          >
                            Library folder path
                          </label>
                          <input
                            id="settings-library-path"
                            type="text"
                            className="settings-library-path-input"
                            placeholder="/home/you/Books"
                            value={libraryPathDraft ?? ""}
                            disabled={librarySaving}
                            onChange={(e) =>
                              setLibraryPathDraft(e.target.value)
                            }
                            onBlur={() => {
                              if (libraryPathDraft != null)
                                void handleLibraryPathCommit(libraryPathDraft);
                            }}
                            onKeyDown={(e) => {
                              if (e.key === "Enter")
                                (e.target as HTMLInputElement).blur();
                            }}
                          />
                          <p className="settings-library-caption">
                            A folder of books (PDF, EPUB, MOBI, Word, text, Markdown) on the machine running
                            Kotoba, auto-imported into the Library tab. Must be
                            inside that machine&apos;s home directory (mounted
                            automatically; <code>~/</code> works) — see README.
                          </p>
                        </div>
                      )}
                      {libraryError && (
                        <div className="settings-error">{libraryError}</div>
                      )}
                    </SettingsGroup>
                    {draft && (
                      <SettingsGroup title="New uploads">
                        <SettingItem
                          label="Listen only"
                          description="Delete an uploaded book for good (not to Trash) once you close it or open another. Library books are always kept."
                          htmlFor="settings-ephemeral"
                        >
                          <Switch
                            id="settings-ephemeral"
                            checked={draft.ephemeral}
                            onChange={(v) =>
                              setDraft({ ...draft, ephemeral: v })
                            }
                          />
                        </SettingItem>
                      </SettingsGroup>
                    )}
                  </>
                ))}

              {active.id === "reading" &&
                (!draft ? (
                  <p className="settings-loading">Loading…</p>
                ) : (
                  <>
                    <SettingsGroup title="Voice and speed">
                      <SettingItem
                        label="Default voice for new documents"
                        description="The engine and voice a new book starts with. A book in another language gets the voice set for that language below."
                      >
                        <button
                          type="button"
                          className="settings-voice-button"
                          onClick={() => setPickerOpen(true)}
                        >
                          {voiceSummary}
                        </button>
                      </SettingItem>
                      {engine &&
                        languageVoiceRows(engine, draft.voice_id, draft.preferred_voices[engine.id]).map((row) => {
                          const id = `settings-language-voice-${row.language}`;
                          const chosen = draft.preferred_voices[engine.id]?.[row.language] ?? "";
                          return (
                            <SettingItem
                              key={row.language}
                              label={`${row.label} books`}
                              description={
                                row.voices.length === 0
                                  ? "No voice installed yet: one is downloaded when a book needs it."
                                  : undefined
                              }
                              htmlFor={id}
                            >
                              <select
                                id={id}
                                value={chosen}
                                onChange={(e) => {
                                  const forEngine = { ...(draft.preferred_voices[engine.id] ?? {}) };
                                  if (e.target.value) forEngine[row.language] = e.target.value;
                                  else delete forEngine[row.language];
                                  setDraft({
                                    ...draft,
                                    preferred_voices: { ...draft.preferred_voices, [engine.id]: forEngine },
                                  });
                                }}
                              >
                                <option value="">Automatic</option>
                                {row.voices.map((v) => (
                                  <option key={v.id} value={v.id}>
                                    {v.name}
                                  </option>
                                ))}
                              </select>
                            </SettingItem>
                          );
                        })}
                      <SettingItem
                        label="Default speed"
                        description="Playback speed for new books."
                        htmlFor="settings-default-speed"
                      >
                        <select
                          id="settings-default-speed"
                          className="settings-speed-select"
                          value={formatSpeedValue(draft.speed)}
                          onChange={(e) =>
                            setDraft({
                              ...draft,
                              speed: Number(e.target.value),
                            })
                          }
                        >
                          {SPEED_OPTIONS.map((s) => (
                            <option key={s} value={formatSpeedValue(s)}>
                              {formatSpeedValue(s)}×
                            </option>
                          ))}
                        </select>
                      </SettingItem>
                    </SettingsGroup>
                    {desktop?.setOverlay && (
                      <SettingsGroup title="Display">
                        <SettingItem
                          label="Show text overlay on screen"
                          description="Shows the sentence being read at the top of your screen, over other apps. Needs the Omarchy plugin (scripts/install-omarchy-overlay.sh)."
                          htmlFor="settings-screen-overlay"
                        >
                          <Switch
                            id="settings-screen-overlay"
                            checked={overlayOn}
                            onChange={(v) => {
                              setOverlayOn(v);
                              storeScreenOverlay(v);
                            }}
                          />
                        </SettingItem>
                      </SettingsGroup>
                    )}
                    <SettingsGroup title="Skip by default">
                      <SettingItem
                        label="Captions"
                        description="Figure and image captions."
                        htmlFor="settings-skip-captions"
                      >
                        <Switch
                          id="settings-skip-captions"
                          checked={draft.skip_captions}
                          onChange={(v) =>
                            setDraft({ ...draft, skip_captions: v })
                          }
                        />
                      </SettingItem>
                      <SettingItem
                        label="Footnotes"
                        description="Notes at the bottom of the page."
                        htmlFor="settings-skip-footnotes"
                      >
                        <Switch
                          id="settings-skip-footnotes"
                          checked={draft.skip_footnotes}
                          onChange={(v) =>
                            setDraft({ ...draft, skip_footnotes: v })
                          }
                        />
                      </SettingItem>
                      <SettingItem
                        label="Tables"
                        description="Tabular data that reads poorly aloud."
                        htmlFor="settings-skip-tables"
                      >
                        <Switch
                          id="settings-skip-tables"
                          checked={draft.skip_tables}
                          onChange={(v) =>
                            setDraft({ ...draft, skip_tables: v })
                          }
                        />
                      </SettingItem>
                      <SettingItem
                        label="Front matter"
                        description="Copyright page, bylines, dedication."
                        htmlFor="settings-skip-front-matter"
                      >
                        <Switch
                          id="settings-skip-front-matter"
                          checked={draft.skip_front_matter}
                          onChange={(v) =>
                            setDraft({ ...draft, skip_front_matter: v })
                          }
                        />
                      </SettingItem>
                      <SettingItem
                        label="References"
                        description="The list of sources at the end of a paper or book."
                        htmlFor="settings-skip-references"
                      >
                        <Switch
                          id="settings-skip-references"
                          checked={draft.skip_references}
                          onChange={(v) =>
                            setDraft({ ...draft, skip_references: v })
                          }
                        />
                      </SettingItem>
                    </SettingsGroup>
                    <SettingsGroup title="Where books start">
                      <SettingItem
                        label="Start books at the first chapter"
                        description="Skip the cover, copyright, contents and similar pages when a book starts. They stay in the chapter list."
                        htmlFor="settings-start-at-body"
                      >
                        <Switch
                          id="settings-start-at-body"
                          checked={settings?.start_at_body ?? true}
                          disabled={startSaving}
                          onChange={(v) => void handleStartAtBodyChange(v)}
                        />
                      </SettingItem>
                      {startError && (
                        <div className="settings-error">{startError}</div>
                      )}
                    </SettingsGroup>
                    <SettingsGroup title="Resuming">
                      <SettingItem
                        label="Rewind a little when resuming"
                        description="After a pause, playback jumps back to the start of the sentence a few seconds earlier: 3 s after 10 seconds, 10 s after 5 minutes, 20 s after an hour or when you reopen a book. Moving the spot yourself skips it."
                        htmlFor="settings-auto-rewind"
                      >
                        <Switch
                          id="settings-auto-rewind"
                          checked={settings?.auto_rewind ?? true}
                          disabled={rewindSaving}
                          onChange={(v) => void handleAutoRewindChange(v)}
                        />
                      </SettingItem>
                      {rewindError && (
                        <div className="settings-error">{rewindError}</div>
                      )}
                      <SettingItem
                        label="Skip back"
                        description="How far the skip-back button and the J key jump."
                        htmlFor="settings-skip-back"
                      >
                        <select
                          id="settings-skip-back"
                          className="settings-speed-select"
                          value={skipBackS(settings)}
                          disabled={skipSaving}
                          onChange={(e) =>
                            void handleSkipChange(
                              "skip_back_s",
                              Number(e.target.value),
                            )
                          }
                        >
                          {SKIP_INTERVAL_OPTIONS.map((s) => (
                            <option key={s} value={s}>
                              {s} seconds
                            </option>
                          ))}
                        </select>
                      </SettingItem>
                      <SettingItem
                        label="Skip forward"
                        description="How far the skip-forward button and the L key jump. The phone uses both too."
                        htmlFor="settings-skip-forward"
                      >
                        <select
                          id="settings-skip-forward"
                          className="settings-speed-select"
                          value={skipForwardS(settings)}
                          disabled={skipSaving}
                          onChange={(e) =>
                            void handleSkipChange(
                              "skip_forward_s",
                              Number(e.target.value),
                            )
                          }
                        >
                          {SKIP_INTERVAL_OPTIONS.map((s) => (
                            <option key={s} value={s}>
                              {s} seconds
                            </option>
                          ))}
                        </select>
                      </SettingItem>
                      {skipError && (
                        <div className="settings-error">{skipError}</div>
                      )}
                    </SettingsGroup>
                  </>
                ))}

              {active.id === "cleanup" &&
                (!settings ? (
                  <p className="settings-loading">Loading…</p>
                ) : (
                  <SettingsGroup title="Images">
                    <SettingItem
                      label="Skip photo credits"
                      description="Don't read image credit lines like 'Getty Images' or 'Library of Congress'. Re-extract a book to apply to books imported before this setting existed."
                      htmlFor="settings-skip-credits"
                    >
                      <Switch
                        id="settings-skip-credits"
                        checked={settings.skip_credits ?? true}
                        disabled={creditsSaving}
                        onChange={(v) => void handleSkipCreditsChange(v)}
                      />
                    </SettingItem>
                    {creditsError && (
                      <div className="settings-error">{creditsError}</div>
                    )}
                  </SettingsGroup>
                ))}

              {active.id === "appearance" && desktop?.theme && (
                <AppearanceSetting bridge={desktop.theme} />
              )}

              {active.id === "backup" && desktop?.backup && (
                <BackupSetting desktop={desktop} bridge={desktop.backup} />
              )}

              {active.id === "updates" && desktop?.updates && (
                <UpdatesSetting bridge={desktop.updates} />
              )}

              {active.id === "stats" && (
                <StatsTab onSelect={(docId) => onOpenBook?.(docId)} />
              )}

              {active.id === "storage" &&
                (!settings ? (
                  <p className="settings-loading">Loading…</p>
                ) : (
                  <>
                    <SettingsGroup title="Audio quality">
                      <SettingItem
                        label="Audio quality"
                        description="Lower quality makes smaller files on this computer and the phone, and faster phone downloads. Applies to audio made from now on; audio already made keeps its quality."
                        htmlFor="settings-audio-quality"
                      >
                        <select
                          id="settings-audio-quality"
                          className="settings-speed-select"
                          value={settings.opus_bitrate_kbps ?? 24}
                          disabled={storageSaving}
                          onChange={(e) =>
                            void handleStorageChange({
                              // The <select> only renders AUDIO_QUALITY_OPTIONS
                              // (16/24/32/48), which is exactly the api's
                              // Literal -- the cast just says that.
                              opus_bitrate_kbps: Number(e.target.value) as 16 | 24 | 32 | 48,
                            })
                          }
                        >
                          {AUDIO_QUALITY_OPTIONS.map((o) => (
                            <option key={o.kbps} value={o.kbps}>
                              {o.label}
                            </option>
                          ))}
                        </select>
                      </SettingItem>
                    </SettingsGroup>
                    <SettingsGroup title="Audio made while listening">
                      <SettingItem
                        label="Keep audio made while listening"
                        description="Prepared books are always kept. Audio made just by listening is removed after a while to save disk space, and made again if you play it again."
                        htmlFor="settings-keep-audio"
                      >
                        <Switch
                          id="settings-keep-audio"
                          checked={settings.keep_synthesized_audio ?? false}
                          disabled={storageSaving}
                          onChange={(v) =>
                            void handleStorageChange({
                              keep_synthesized_audio: v,
                            })
                          }
                        />
                      </SettingItem>
                      <SettingItem
                        label="Remove unused audio after"
                        description="Days without listening before audio made while listening is removed (1–365). Prepared books are not affected."
                        htmlFor="settings-retention-days"
                      >
                        <span className="settings-retention">
                          <input
                            id="settings-retention-days"
                            type="number"
                            min={1}
                            max={365}
                            className="settings-retention-input"
                            disabled={
                              storageSaving ||
                              (settings.keep_synthesized_audio ?? false)
                            }
                            value={
                              retentionDraft ??
                              String(settings.audio_retention_days ?? 7)
                            }
                            onChange={(e) => setRetentionDraft(e.target.value)}
                            onBlur={() => {
                              if (retentionDraft == null) return;
                              const n = Math.round(Number(retentionDraft));
                              setRetentionDraft(null);
                              if (
                                !Number.isFinite(n) ||
                                n === (settings.audio_retention_days ?? 7)
                              )
                                return;
                              void handleStorageChange({
                                audio_retention_days: Math.min(
                                  365,
                                  Math.max(1, n),
                                ),
                              });
                            }}
                            onKeyDown={(e) => {
                              if (e.key === "Enter")
                                (e.target as HTMLInputElement).blur();
                            }}
                          />{" "}
                          days
                        </span>
                      </SettingItem>
                      {storageError && (
                        <div className="settings-error">{storageError}</div>
                      )}
                    </SettingsGroup>
                    <SettingsGroup title="Audio on this computer">
                      <StorageAudioList />
                    </SettingsGroup>
                  </>
                ))}
            </div>
          </div>

          {active.id !== "stats" && (
            <div className="settings-footer">
              <span className="settings-footer-note">
                Voice, speed, skip and upload options need Save; other settings
                apply immediately.
              </span>
              {error && <div className="settings-error">{error}</div>}
              <button
                type="button"
                className="settings-save"
                disabled={saving || !draft}
                onClick={() => void handleSave()}
              >
                {saving ? "Saving…" : "Save"}
              </button>
            </div>
          )}
        </div>
      </div>

      {voiceManagerOpen && (
        <VoiceManager onClose={() => setVoiceManagerOpen(false)} />
      )}

      {pickerOpen && draft && (
        <EngineVoicePicker
          selected={{ engineId: draft.engine_id, voiceId: draft.voice_id }}
          onSelect={(engineId, voiceId) => {
            setDraft((d) =>
              d ? { ...d, engine_id: engineId, voice_id: voiceId } : d,
            );
            setPickerOpen(false);
          }}
          onClose={() => setPickerOpen(false)}
        />
      )}
    </>
  );
}
