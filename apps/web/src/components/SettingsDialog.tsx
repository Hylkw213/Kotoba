import { useEffect, useState } from "react";
import * as api from "../api/client";
import { useReaderStore } from "../store/reader";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { getDesktopBridge } from "../lib/desktop";
import { EngineVoicePicker } from "./EngineVoicePicker";
import { VoiceManager } from "./VoiceManager";
import { GPU_MODE_OPTIONS } from "./gpuMode";
import type { GpuMode, GpuStatus } from "../api/types";
import "../settings.css";

// How often the GPU section polls `GET /api/gpu` while the dialog is open
// (stops the instant it unmounts -- see the `useEffect` cleanup below).
const GPU_POLL_INTERVAL_MS = 3000;

/** `gpu.engines` is keyed by engine id, not display name -- looks up the
 * catalog entry for a human label in the budget bar's segment tooltips,
 * falling back to the id itself for an engine that's since vanished from
 * the catalog (shouldn't happen in practice, but a bar segment should
 * never crash over it). */
function engineLabel(engines: { id: string; display_name: string }[], id: string): string {
  return engines.find((e) => e.id === id)?.display_name ?? id;
}

/** Speed options for the "Default speed" `<select>`: 0.5-3.0 in 0.1 steps
 * (same range `SettingsUpdate.default_speed`/`DocumentSettingsUpdate.speed`
 * accept server-side — see `apps/api/app/models.py`). */
function buildSpeedOptions(): number[] {
  const out: number[] = [];
  for (let tenths = 5; tenths <= 30; tenths++) out.push(tenths / 10);
  return out;
}
const SPEED_OPTIONS = buildSpeedOptions();

interface SettingsDraft {
  engine_id: string;
  voice_id: string;
  speed: number;
  skip_captions: boolean;
  skip_footnotes: boolean;
  skip_tables: boolean;
  skip_front_matter: boolean;
  ephemeral: boolean;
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
export function SettingsDialog({ onClose }: { onClose: () => void }) {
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

  // GPU mode applies immediately on click (it's a live system switch, not
  // a "new document" default like everything in `draft`/`handleSave`
  // below) -- its own tiny saving/error state, independent of the rest of
  // this dialog's Save button.
  const [gpuSaving, setGpuSaving] = useState(false);
  const [gpuError, setGpuError] = useState<string | null>(null);

  // `GET /api/gpu`'s live budget numbers (`EngineManager.vram_status`) --
  // polled only while this dialog is mounted, per the plan's "while open"
  // brief; `vram_reserve_mb` is a second live switch, same shape as
  // `gpu_mode`'s own saving/error state above, with its own local draft so
  // typing doesn't fight the poll's periodic `settings` refresh.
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
        ephemeral: settings.default_ephemeral ?? false,
      });
    }
  }, [settings, draft]);

  // Same "seed once, never clobber an in-progress edit" rule as `draft`
  // above -- `saveSettings`'s response would otherwise reset the input
  // mid-typing every time the GPU poll happens to land right after.
  useEffect(() => {
    if (settings && reserveDraft === null) setReserveDraft(settings.vram_reserve_mb);
  }, [settings, reserveDraft]);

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

  async function handleGpuModeChange(mode: GpuMode): Promise<void> {
    if (!settings || settings.gpu_mode === mode || gpuSaving) return;
    setGpuSaving(true);
    setGpuError(null);
    try {
      await saveSettings({ gpu_mode: mode });
    } catch (err) {
      setGpuError(String(err));
    } finally {
      setGpuSaving(false);
    }
  }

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
        default_ephemeral: draft.ephemeral,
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
        <div className="modal settings-dialog" onClick={(e) => e.stopPropagation()}>
          <div className="modal-header">
            <h2>Settings</h2>
            <button className="modal-close" aria-label="Close" onClick={onClose}>
              ×
            </button>
          </div>

          <p className="settings-note">
            These apply to newly uploaded documents; change a document's own voice from the
            player bar.
          </p>

          {engines.some((e) => e.supports_voice_management) && (
            <fieldset className="settings-gpu-section settings-voices-section">
              <legend>Voices</legend>
              <div className="settings-row">
                <span className="settings-label">Download, delete and blend voices</span>
                <button
                  type="button"
                  className="settings-voice-button"
                  onClick={() => setVoiceManagerOpen(true)}
                >
                  Manage voices…
                </button>
              </div>
            </fieldset>
          )}

          <fieldset className="settings-gpu-section">
            <legend>GPU</legend>
            {!settings ? (
              <p className="settings-loading">Loading…</p>
            ) : (
              <>
                <div className="settings-gpu-modes" role="radiogroup" aria-label="GPU mode">
                  {GPU_MODE_OPTIONS.map((opt) => (
                    <label
                      key={opt.value}
                      className={`settings-gpu-mode${settings.gpu_mode === opt.value ? " selected" : ""}`}
                    >
                      <input
                        type="radio"
                        name="gpu-mode"
                        value={opt.value}
                        checked={settings.gpu_mode === opt.value}
                        disabled={gpuSaving}
                        onChange={() => void handleGpuModeChange(opt.value)}
                      />
                      <span className="settings-gpu-mode-label">{opt.label}</span>
                      <span className="settings-gpu-mode-description">{opt.description}</span>
                    </label>
                  ))}
                </div>
                {gpuError && <div className="settings-error">{gpuError}</div>}

                {engines.some((e) => e.loaded) && (
                  <div className="settings-gpu-vram" aria-label="VRAM currently held">
                    <span className="settings-gpu-vram-label">VRAM held:</span>
                    {engines
                      .filter((e) => e.loaded)
                      .map((e) => (
                        <span className="settings-gpu-vram-entry" key={e.id}>
                          {e.display_name}
                          {typeof e.vram_used_mb === "number"
                            ? ` ${Math.round(e.vram_used_mb)} MB`
                            : " —"}
                        </span>
                      ))}
                  </div>
                )}

                <div className="settings-row settings-gpu-reserve">
                  <label className="settings-label" htmlFor="settings-vram-reserve">
                    VRAM to keep free for other apps
                  </label>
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
                        setReserveDraft(e.target.value === "" ? null : Number(e.target.value))
                      }
                      onBlur={() => {
                        if (reserveDraft != null) void handleReserveCommit(reserveDraft);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") (e.target as HTMLInputElement).blur();
                      }}
                    />
                    <span className="settings-gpu-reserve-unit">MB</span>
                  </span>
                </div>
                {reserveError && <div className="settings-error">{reserveError}</div>}

                {gpuStatus && !gpuStatus.available && (
                  <p className="settings-gpu-budget-unavailable">
                    VRAM info isn't available on this host — the governor is disabled; synthesis
                    is never blocked or unloaded for VRAM.
                  </p>
                )}

                {gpuStatus?.available && gpuStatus.total_mb && (
                  <div className="settings-gpu-budget">
                    <div
                      className="settings-gpu-budget-bar"
                      role="img"
                      aria-label={`${Math.round(gpuStatus.used_mb ?? 0)} of ${Math.round(
                        gpuStatus.total_mb,
                      )} MB VRAM used, budget ${Math.round(gpuStatus.budget_mb ?? 0)} MB`}
                    >
                      {Object.entries(gpuStatus.engines).map(([id, mb]) => (
                        <span
                          key={id}
                          className="settings-gpu-budget-seg settings-gpu-budget-seg-engine"
                          style={{ width: `${(mb / gpuStatus.total_mb!) * 100}%` }}
                          title={`${engineLabel(engines, id)}: ${Math.round(mb)} MB`}
                        />
                      ))}
                      {gpuStatus.others_mb != null && gpuStatus.others_mb > 0 && (
                        <span
                          className="settings-gpu-budget-seg settings-gpu-budget-seg-others"
                          style={{ width: `${(gpuStatus.others_mb / gpuStatus.total_mb) * 100}%` }}
                          title={`Other apps: ${Math.round(gpuStatus.others_mb)} MB`}
                        />
                      )}
                      <span
                        className="settings-gpu-budget-reserve-marker"
                        style={{
                          left: `${((gpuStatus.total_mb - gpuStatus.reserve_mb) / gpuStatus.total_mb) * 100}%`,
                        }}
                        title={`Reserve: ${gpuStatus.reserve_mb} MB kept free`}
                      />
                    </div>
                    <div className="settings-gpu-budget-legend">
                      {Math.round(gpuStatus.used_mb ?? 0)} / {Math.round(gpuStatus.budget_mb ?? 0)} MB
                      budget ({Math.round(gpuStatus.total_mb)} MB total)
                      {gpuStatus.pressure && (
                        <span className="settings-gpu-budget-pressure"> — VRAM pressure</span>
                      )}
                    </div>
                  </div>
                )}
              </>
            )}
          </fieldset>

          <fieldset className="settings-library-section">
            <legend>Library</legend>
            {!settings ? (
              <p className="settings-loading">Loading…</p>
            ) : (
              <>
                {desktop ? (
                  <>
                    <span className="settings-label">Library folder path</span>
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
                      A folder of PDF/EPUB books, auto-imported into the Library tab. Must be
                      inside your home folder.
                    </p>
                  </>
                ) : (
                  <>
                    <label className="settings-label" htmlFor="settings-library-path">
                      Library folder path
                    </label>
                    <input
                      id="settings-library-path"
                      type="text"
                      className="settings-library-path-input"
                      placeholder="/home/you/Books"
                      value={libraryPathDraft ?? ""}
                      disabled={librarySaving}
                      onChange={(e) => setLibraryPathDraft(e.target.value)}
                      onBlur={() => {
                        if (libraryPathDraft != null) void handleLibraryPathCommit(libraryPathDraft);
                      }}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") (e.target as HTMLInputElement).blur();
                      }}
                    />
                    <p className="settings-library-caption">
                      A folder of PDF/EPUB books on the machine running Kotoba, auto-imported into
                      the Library tab. Must be inside that machine&apos;s home directory (mounted
                      automatically; <code>~/</code> works) — see README.
                    </p>
                  </>
                )}
                {libraryError && <div className="settings-error">{libraryError}</div>}
              </>
            )}
          </fieldset>

          {!draft ? (
            <p className="settings-loading">Loading…</p>
          ) : (
            <>
              <div className="settings-row">
                <span className="settings-label">Default voice for new documents</span>
                <button
                  type="button"
                  className="settings-voice-button"
                  onClick={() => setPickerOpen(true)}
                >
                  {voiceSummary}
                </button>
              </div>

              <div className="settings-row">
                <label className="settings-label" htmlFor="settings-default-speed">
                  Default speed
                </label>
                <select
                  id="settings-default-speed"
                  className="settings-speed-select"
                  value={draft.speed.toFixed(1)}
                  onChange={(e) => setDraft({ ...draft, speed: Number(e.target.value) })}
                >
                  {SPEED_OPTIONS.map((s) => (
                    <option key={s} value={s.toFixed(1)}>
                      {s.toFixed(1)}×
                    </option>
                  ))}
                </select>
              </div>

              <fieldset className="settings-skip-toggles">
                <legend>Skip by default</legend>
                <label>
                  <input
                    type="checkbox"
                    checked={draft.skip_captions}
                    onChange={(e) => setDraft({ ...draft, skip_captions: e.target.checked })}
                  />
                  Captions
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={draft.skip_footnotes}
                    onChange={(e) => setDraft({ ...draft, skip_footnotes: e.target.checked })}
                  />
                  Footnotes
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={draft.skip_tables}
                    onChange={(e) => setDraft({ ...draft, skip_tables: e.target.checked })}
                  />
                  Tables
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={draft.skip_front_matter}
                    onChange={(e) => setDraft({ ...draft, skip_front_matter: e.target.checked })}
                  />
                  Front matter (copyright page, bylines, dedication)
                </label>
              </fieldset>

              <fieldset className="settings-skip-toggles">
                <legend>New uploads</legend>
                <label>
                  <input
                    type="checkbox"
                    checked={draft.ephemeral}
                    onChange={(e) => setDraft({ ...draft, ephemeral: e.target.checked })}
                  />
                  Listen only — don&apos;t keep the book
                </label>
                <p className="settings-library-caption">
                  An uploaded book is deleted for good (not moved to Trash) as soon as you close
                  it or open another one. Library books are always kept.
                </p>
              </fieldset>

              {error && <div className="settings-error">{error}</div>}

              <button
                type="button"
                className="settings-save"
                disabled={saving}
                onClick={() => void handleSave()}
              >
                {saving ? "Saving…" : "Save"}
              </button>
            </>
          )}
        </div>
      </div>

      {voiceManagerOpen && <VoiceManager onClose={() => setVoiceManagerOpen(false)} />}

      {pickerOpen && draft && (
        <EngineVoicePicker
          selected={{ engineId: draft.engine_id, voiceId: draft.voice_id }}
          onSelect={(engineId, voiceId) => {
            setDraft((d) => (d ? { ...d, engine_id: engineId, voice_id: voiceId } : d));
            setPickerOpen(false);
          }}
          onClose={() => setPickerOpen(false)}
        />
      )}
    </>
  );
}
