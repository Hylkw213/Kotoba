import { useEffect, useState } from "react";
import * as api from "../api/client";
import type { Engine, GpuStatus } from "../api/types";
import { availabilityReason, bannerEngines, detailedReason, shortReason } from "./engineAvailability";
import { useReaderStore } from "../store/reader";
import { useAsyncAction } from "../lib/useAsyncAction";

// How often the banner polls `GET /api/gpu` for `pressure` while mounted
// (i.e. always -- see the module docstring below) -- `pressure` isn't part
// of `engines`/the `engine.status` SSE stream (it's a whole-card flag, not
// per-engine), so it needs its own light poll. Matches `SettingsDialog`'s
// own GPU-section poll cadence for consistency.
const GPU_POLL_INTERVAL_MS = 3000;

function DismissIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" aria-hidden="true" focusable="false">
      <path d="M2.5 2.5l7 7M9.5 2.5l-7 7" />
    </svg>
  );
}

/** Engine load/download progress strip, seeded from `GET /api/engines` and
 * kept live by the global SSE stream's `engine.status` events (see
 * `App.tsx`). Scoped to the current document's own active engine
 * (`activeEngineId`, i.e. `doc.engine_id`) — an unrelated engine stuck
 * `loading`/`error`/`unreachable` (e.g. an engine whose model failed to
 * download) has nothing to do with a document happily playing on a
 * different engine, and its status already has a home in the
 * `EngineVoicePicker` cards; it must not also flood this banner on every
 * page view. `ready`/`idle` engines never show, so the banner disappears
 * once the active engine settles. Full engine details (voices, license,
 * GPU hint) live in the `EngineVoicePicker`, not here. */
export function StatusBanner({
  engines,
  activeEngineId,
}: {
  engines: Engine[];
  activeEngineId: string | null;
}) {
  // Dismissing a banner hides it until that engine's reason text actually
  // changes (a fresh failure, a progress update, or it clearing) — keyed by
  // engine id -> the exact reason string that was dismissed.
  const [dismissed, setDismissed] = useState<Record<string, string>>({});

  const settings = useReaderStore((s) => s.settings);
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const saveSettings = useReaderStore((s) => s.saveSettings);
  // "dismissible-but-sticky": a manual × hides the notice for as long as
  // gpu_mode stays "paused" (no auto re-showing mid-session), but it comes
  // back the next time the app pauses again -- reset the moment gpu_mode
  // leaves "paused" (whether via the notice's own "Resume" button or the
  // Settings dialog), so re-pausing later shows it fresh.
  const [pausedNoticeDismissed, setPausedNoticeDismissed] = useState(false);
  const { run: runResume, pending: resuming, error: resumeError } = useAsyncAction();

  // VRAM pressure: same "dismissible-but-sticky" shape as the paused
  // notice above, but driven by `GET /api/gpu` polling rather than the
  // settings store (`pressure` clears itself automatically -- there's no
  // "Resume" action to take, so the dismiss just resets the moment
  // pressure actually clears, letting a future pressure event show fresh).
  const [gpuStatus, setGpuStatus] = useState<GpuStatus | null>(null);
  const [pressureNoticeDismissed, setPressureNoticeDismissed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    async function poll(): Promise<void> {
      try {
        const status = await api.getGpuStatus();
        if (!cancelled) setGpuStatus(status);
      } catch {
        // Transient fetch failure -- keep the last known status rather
        // than flashing the notice away; the next tick will retry.
      }
    }
    void poll();
    const id = window.setInterval(() => void poll(), GPU_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  useEffect(() => {
    if (!gpuStatus?.pressure) setPressureNoticeDismissed(false);
  }, [gpuStatus?.pressure]);

  // The banner (unlike SettingsDialog) is mounted from app start, so it's
  // the thing responsible for the first `GET /api/settings` fetch that
  // would otherwise only happen when the Settings dialog is opened.
  useEffect(() => {
    if (!settings) void loadSettings();
  }, [settings, loadSettings]);

  useEffect(() => {
    if (settings?.gpu_mode !== "paused") setPausedNoticeDismissed(false);
  }, [settings?.gpu_mode]);

  async function handleResume(): Promise<void> {
    await runResume(() => saveSettings({ gpu_mode: "balanced" }));
  }

  const showPausedNotice = settings?.gpu_mode === "paused" && !pausedNoticeDismissed;
  const showPressureNotice = Boolean(gpuStatus?.pressure) && !pressureNoticeDismissed;
  const pressureText =
    gpuStatus?.pressure && gpuStatus.others_mb != null
      ? `Synthesis paused — other apps are using ${Math.round(gpuStatus.others_mb)} MB of VRAM`
      : "Synthesis paused — not enough free VRAM";

  const notable = bannerEngines(engines, activeEngineId).filter(
    (e) => dismissed[e.id] !== (availabilityReason(e) ?? ""),
  );
  if (notable.length === 0 && !showPausedNotice && !showPressureNotice) return null;

  return (
    <div className="status-banner" role="status">
      {showPressureNotice && (
        <span className="engine gpu-pressure-notice">
          <span className="status-banner-text gpu-paused-text">{pressureText}</span>
          <button
            type="button"
            className="status-banner-dismiss"
            aria-label="Dismiss VRAM-pressure notice"
            onClick={() => setPressureNoticeDismissed(true)}
          >
            <DismissIcon />
          </button>
        </span>
      )}
      {showPausedNotice && (
        <span className="engine gpu-paused-notice">
          <span className="status-banner-text gpu-paused-text">Synthesis paused — GPU free for other apps</span>
          <button
            type="button"
            className="gpu-paused-resume"
            disabled={resuming}
            onClick={() => void handleResume()}
          >
            {resuming ? "Resuming…" : "Resume"}
          </button>
          {resumeError && <span className="settings-error">{resumeError}</span>}
          <button
            type="button"
            className="status-banner-dismiss"
            aria-label="Dismiss GPU-paused notice"
            onClick={() => setPausedNoticeDismissed(true)}
          >
            <DismissIcon />
          </button>
        </span>
      )}
      {notable.map((e) => {
        const reason = availabilityReason(e);
        const fullTitle = detailedReason(e);
        return (
          <span className="engine" key={e.id} title={fullTitle}>
            <span className={`status-dot ${e.availability}`} />
            <span className="status-banner-text">
              {e.display_name}
              {reason && <span className="engine-progress"> — {shortReason(reason, 120)}</span>}
            </span>
            <button
              type="button"
              className="status-banner-dismiss"
              aria-label={`Dismiss ${e.display_name} status`}
              onClick={() => setDismissed((d) => ({ ...d, [e.id]: reason ?? "" }))}
            >
              <DismissIcon />
            </button>
          </span>
        );
      })}
    </div>
  );
}
