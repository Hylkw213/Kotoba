import { useEffect, useState } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import { useJobProgress, type JobSnapshot } from "../player/useJobProgress";
import { ProgressBar } from "./ProgressBar";
import type { Engine } from "../api/types";
import type { ExportListItem, ProgressSnapshot } from "../api/exports";
import type { ExportDoneEvent, ExportFailedEvent, ExportProgressEvent } from "../api/types";

/** Format the progress rate as a realtime factor for display. The backend's
 * `rate_label` now labels every export stage correctly (synthesizing,
 * decoding, and encoding all show "× realtime" when the weight is in
 * audio-seconds), so prefer it when present. Fall back to client-side
 * formatting only for older payloads that don't include it. */
export function realtimeRateLabel(snapshot: JobSnapshot): string | undefined {
  // Prefer backend-computed rate_label when available
  if (snapshot.rate_label != null) {
    return snapshot.rate_label;
  }
  // Fallback for older payloads without rate_label
  return snapshot.rate != null ? `${snapshot.rate.toFixed(1)}× realtime` : undefined;
}

const STAGE_TITLES: Record<string, string> = {
  synthesizing: "Synthesizing",
  decoding: "Decoding",
};

/** Human label for the progress bar, e.g. "Synthesizing: 3 / 12 chunks" or
 * "Encoding MP3: 40 / 125 s" -- `stage`/`done`/`total`/`unit` are all real,
 * published progress now (`decoding` and `encoding` included, not just
 * `synthesizing`), so every stage gets the same treatment rather than a
 * special-cased indeterminate bar for the later ones.
 *
 * Two stages get special-cased rather than falling into the generic
 * "<Title>: done / total unit" template above:
 *  - `pending` -- the tracker hasn't called `start()` yet (or a just-
 *    created job's row hasn't picked up its first snapshot). There's no
 *    meaningful done/total yet, so showing e.g. "Processing: 771 / 771
 *    chunks" (stale/default numbers) reads as already-finished work that
 *    hasn't happened -- "Starting…" is honest instead.
 *  - `synthesizing` with `done === total` -- `services/export.py`'s
 *    `run_export` always starts the tracker in "synthesizing" even on a
 *    fully-cached resume (see that module's docstring), so a resume whose
 *    synthesis stage is instantly 100% would otherwise flash "Synthesizing:
 *    771 / 771 chunks" before the tracker moves on to decoding -- misleading
 *    in the same way ("still working" when it's actually already done).
 *    "Synthesized (cached)" says what actually happened. */
export function stageLabel(snapshot: JobSnapshot, format: string | null): string {
  const stage = snapshot.stage ?? "";
  if (stage === "pending") {
    return snapshot.message || "Starting…";
  }
  if (stage === "synthesizing" && snapshot.done != null && snapshot.total != null && snapshot.done === snapshot.total) {
    return "Synthesized (cached)";
  }
  const title =
    stage === "encoding"
      ? `Encoding ${(format ?? "").toUpperCase()}`
      : (STAGE_TITLES[stage] ?? (stage ? stage[0].toUpperCase() + stage.slice(1) : "Processing"));
  if (snapshot.done != null && snapshot.total != null) {
    return `${title}: ${snapshot.done} / ${snapshot.total} ${snapshot.unit || "chunks"}`;
  }
  return snapshot.message || title;
}

// The legacy 0-100 composite number's per-stage ceilings -- mirrors
// `_SYNTH_PROGRESS_MAX`/`_DECODE_PROGRESS_MAX` in `services/export.py`
// (synthesizing owns 0-85, decoding 85-92, encoding 92-99). `stage` now
// comes from `snapshot.interrupted_stage` directly (see
// `cancelledStageLabel`); this bucketing survives only as the fallback for
// rows persisted before that field existed.
const SYNTH_PROGRESS_MAX = 85;
const DECODE_PROGRESS_MAX = 92;

/** Inverse of `_legacy_progress_number` in `services/export.py`: which
 * real stage a legacy 0-100 composite progress number falls in. Each
 * stage owns a disjoint slice of 0-100, so the number's raw VALUE
 * reliably identifies the stage even though (per bug #1) it's useless as
 * a user-facing percentage on its own. Fallback only -- see
 * `cancelledStageLabel`. */
function stageFromLegacyProgress(legacyProgress: number): "synthesizing" | "decoding" | "encoding" {
  if (legacyProgress > DECODE_PROGRESS_MAX) return "encoding";
  if (legacyProgress > SYNTH_PROGRESS_MAX) return "decoding";
  return "synthesizing";
}

/** Label for a cancelled export row, e.g. "Cancelled while decoding (16%)"
 * -- stage-aware and relative to THAT stage's own progress, unlike the
 * naive `Cancelled at {item.progress}%`, which reads the legacy 0-100
 * composite number (synth stage capped at 85, decode at 92, encode at 99 --
 * see `_legacy_progress_number` in `services/export.py`). That composite
 * number is *meant* to represent "how far through the whole job", but its
 * per-stage caps make it wildly misleading read on its own: cancelling 16%
 * into decoding (chunk 121/771) landed the legacy number at 86 -- "Cancelled
 * at 86%" -- which looks nearly done when in truth the slow decode/encode
 * tail hadn't even started.
 *
 * Which stage was interrupted comes straight off `snapshot.interrupted_stage`
 * now: `ProgressTracker.set_stage()` (`services/progress.py`) latches it the
 * moment a terminal `"cancelled"`/`"failed"` stage is entered, so
 * `run_export`'s `CancelledError` handler going through `set_stage()` is
 * enough -- no more inferring the stage from the legacy 0-100 number's
 * per-stage bucket. `legacyProgress` (`item.progress`) is kept only as the
 * fallback for rows persisted before this field existed (`interrupted_stage`
 * absent/`null` on the snapshot), via `stageFromLegacyProgress` below.
 *
 * `snapshot.fraction` (from the job row's persisted `progress_snapshot`, or
 * -- while this component is still mounted from before the cancel -- the
 * last live `export.progress` tick `useJobProgress` received) gives the
 * actual stage-relative percentage either way: it's NOT touched by
 * `set_stage("cancelled"/"failed", ...)` (that call passes no `total=`, so
 * the underlying done/total *weight* counters -- and therefore `fraction`
 * -- are left exactly as the interrupted stage last computed them).
 *
 * Falls back to the legacy composite percentage only when no fraction at
 * all is available (a job cancelled before the tracker ever published
 * anything). */
export function cancelledStageLabel(
  snapshot: Pick<ProgressSnapshot, "fraction" | "interrupted_stage"> | null | undefined,
  legacyProgress: number,
): string {
  if (snapshot?.fraction == null) {
    return `Cancelled at ${Math.round(legacyProgress)}%`;
  }
  const stage = snapshot.interrupted_stage ?? stageFromLegacyProgress(legacyProgress);
  const pct = Math.round(snapshot.fraction * 100);
  return `Cancelled while ${stage} (${pct}%)`;
}

/** Seeds `useJobProgress`'s first render from the row's own persisted
 * `progress_snapshot` (or, failing that, its legacy 0-100 `progress`) --
 * this is what makes reopening the dialog on a still-running job (or a
 * fresh GET landing right after a Resume) show its true fraction
 * immediately instead of a blank/zero bar for the ~2s until the first SSE
 * tick or poll lands. */
export function initialSnapshotFor(item: ExportListItem): JobSnapshot | null {
  if (item.progress_snapshot) {
    return {
      ...item.progress_snapshot,
      fraction: item.progress_snapshot.fraction ?? item.progress / 100,
    };
  }
  if (item.progress > 0) {
    return { fraction: Math.min(Math.max(item.progress / 100, 0), 1) };
  }
  return null;
}

/** "Your exports" list inside `ExportDialog`: every past/running export job
 * for the current doc, with a download link once `done`, a progress bar
 * while `running`, and retry/delete controls.
 *
 * Fetches fresh from `GET /api/docs/{id}/exports` on mount (so reopening
 * the dialog while a job is running -- or after closing/reopening the
 * whole app -- shows accurate state instead of stale component state), then
 * keeps itself current purely by re-fetching whenever the doc's SSE topic
 * reports an `export.*` event (mirrors `ExportDialog`'s own
 * `export.progress`/`export.done`/`export.failed` subscription) rather than
 * polling `GET /api/jobs/{id}` -- one list call already carries progress,
 * size, and the eventual download URL together.
 */
export function ExportsPanel({
  docId,
  onStartedRetry,
  pendingJobId,
  onItemsChange,
}: {
  docId: string;
  /** Called right after a "Retry" successfully resubmits a job, so
   * `ExportDialog` can e.g. clear its own "start a new export" form state
   * if it happens to be mid-way through one. Optional -- purely a courtesy
   * hook, the panel refetches itself either way. */
  onStartedRetry?: () => void;
  /** A job id `ExportDialog`'s own top form just created, not yet
   * reflected in our fetched `items`. Triggers an immediate refetch
   * instead of waiting for an `export.progress` SSE tick to notice a job
   * we don't recognize -- for a fast engine on a short doc, synthesis can
   * otherwise finish before that round trip ever lands, so the job would
   * skip straight from absent to `done` and never render as `running`. */
  pendingJobId?: string | null;
  /** Fired whenever the fetched/refetched list changes, so `ExportDialog`
   * can check the top form's settings against it (see
   * `findMatchingExport`) and avoid starting a redundant duplicate export
   * when a matching one already exists below. */
  onItemsChange?: (items: ExportListItem[]) => void;
}) {
  const engines = useReaderStore((s) => s.engines);

  const [items, setItems] = useState<ExportListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retryingId, setRetryingId] = useState<string | null>(null);
  const [confirmingId, setConfirmingId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  // Seeds a just-created/-resumed job's very first progress render from the
  // `resumed_from` the create call itself returned -- deterministic, unlike
  // `initialSnapshotFor` above, which depends on the subsequent list refetch
  // racing the background job's first published snapshot.
  const [resumedSeed, setResumedSeed] = useState<Record<string, JobSnapshot>>({});

  async function refresh(): Promise<void> {
    try {
      const list = await api.listExports(docId);
      setItems(list);
      setError(null);
    } catch (err) {
      setError(String(err));
    }
  }

  useEffect(() => {
    setItems(null);
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId]);

  useEffect(() => {
    if (items) onItemsChange?.(items);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items]);

  useEffect(() => {
    if (pendingJobId) void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pendingJobId]);

  useEffect(() => {
    const sub = subscribeToEvents(docEventsUrl(docId), {
      "export.progress": (evt: ExportProgressEvent) => {
        setItems((prev) => {
          if (!prev || !prev.some((i) => i.job_id === evt.job_id)) {
            void refresh(); // a job started elsewhere (e.g. the form above) -- pick it up
            return prev;
          }
          return prev.map((i) =>
            i.job_id === evt.job_id
              ? { ...i, status: "running", progress: evt.progress, message: evt.message }
              : i,
          );
        });
      },
      // `done`/`failed` need the fresh size/filename/download_url (or
      // error) a bare event payload doesn't carry, so just refetch.
      "export.done": (_evt: ExportDoneEvent) => void refresh(),
      "export.failed": (_evt: ExportFailedEvent) => void refresh(),
    });
    return () => sub.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId]);

  async function retry(item: ExportListItem): Promise<void> {
    setRetryingId(item.job_id);
    try {
      const { job_id, resumed_from } = await api.createExport(docId, {
        format: item.format ?? "m4b",
        engine_id: item.engine_id,
        voice_id: item.voice_id,
        speed: item.speed,
        include_skippable: item.include_skippable,
      });
      if (resumed_from) {
        setResumedSeed((prev) => ({
          ...prev,
          [job_id]: {
            fraction: resumed_from.total > 0 ? resumed_from.done / resumed_from.total : 0,
            done: resumed_from.done,
            total: resumed_from.total,
          },
        }));
      }
      onStartedRetry?.();
      await refresh();
    } catch (err) {
      setError(String(err));
    } finally {
      setRetryingId(null);
    }
  }

  async function handleCancel(jobId: string): Promise<void> {
    try {
      await api.cancelExport(jobId);
      // Refetch to get the updated cancelled status
      await refresh();
    } catch (err) {
      setError(String(err));
    }
  }

  async function confirmDelete(jobId: string): Promise<void> {
    setDeletingId(jobId);
    try {
      await api.deleteExport(jobId);
      setItems((prev) => (prev ? prev.filter((i) => i.job_id !== jobId) : prev));
    } catch (err) {
      setError(String(err));
    } finally {
      setDeletingId(null);
      setConfirmingId(null);
    }
  }

  if (items === null) {
    return (
      <div className="exports-panel">
        <h3 className="exports-panel-title">Your exports</h3>
        <p className="exports-panel-empty">Loading…</p>
      </div>
    );
  }

  return (
    <div className="exports-panel">
      <h3 className="exports-panel-title">Your exports</h3>
      {error && <div className="export-error">{error}</div>}
      {items.length === 0 ? (
        <p className="exports-panel-empty">No exports yet.</p>
      ) : (
        <ul className="exports-list">
          {items.map((item) => (
            <ExportItemRow
              key={item.job_id}
              docId={docId}
              item={item}
              engines={engines}
              retryingId={retryingId}
              confirmingId={confirmingId}
              deletingId={deletingId}
              initialProgress={resumedSeed[item.job_id] ?? initialSnapshotFor(item)}
              onRetry={() => void retry(item)}
              onCancel={() => void handleCancel(item.job_id)}
              onDeleteClick={() => setConfirmingId(item.job_id)}
              onDeleteCancel={() => setConfirmingId(null)}
              onDeleteConfirm={() => void confirmDelete(item.job_id)}
            />
          ))}
        </ul>
      )}
    </div>
  );
}

/** One `<li>` in the exports list. Its own component (not inlined in
 * `ExportsPanel`'s `.map()`) specifically so `useJobProgress` -- a hook --
 * gets called a stable number of times *per component instance* rather
 * than once per array element inside the parent: calling a hook directly
 * inside `items.map()` on the parent means the PARENT's hook-call count
 * changes whenever the list grows/shrinks (e.g. 0 -> 1 exports, exactly
 * what happens the moment a job is first created), which breaks React's
 * Rules of Hooks and throws "Rendered more hooks than during the previous
 * render" (error #310) -- confirmed live: the panel silently wedged
 * (stuck on its last successful render, "No exports yet") the instant the
 * first export of a dialog session was started. */
function ExportItemRow({
  docId,
  item,
  engines,
  retryingId,
  confirmingId,
  deletingId,
  initialProgress,
  onRetry,
  onCancel,
  onDeleteClick,
  onDeleteCancel,
  onDeleteConfirm,
}: {
  docId: string;
  item: ExportListItem;
  engines: Engine[];
  retryingId: string | null;
  confirmingId: string | null;
  deletingId: string | null;
  initialProgress: JobSnapshot | null;
  onRetry: () => void;
  onCancel: () => void;
  onDeleteClick: () => void;
  onDeleteCancel: () => void;
  onDeleteConfirm: () => void;
}) {
  const engine = engines.find((e) => e.id === item.engine_id);
  const voice = engine?.voices.find((v) => v.id === item.voice_id);
  const settingsLabel = [engine?.display_name ?? item.engine_id, voice?.name, speedLabel(item.speed)]
    .filter(Boolean)
    .join(" · ");

  const jobProgress = useJobProgress(docId, item.job_id, initialProgress);
  const displayProgress = item.status === "running" ? jobProgress : null;

  return (
    <li className={`exports-item exports-item-${item.status}`}>
      <div className="exports-item-row">
        <span className={`exports-badge exports-badge-${item.format ?? "unknown"}`}>
          {(item.format ?? "?").toUpperCase()}
        </span>
        <span className="exports-item-settings">{settingsLabel || "—"}</span>
        <span className="exports-item-date">{relativeTime(item.created_at)}</span>
        {confirmingId === item.job_id ? (
          <span className="exports-item-confirm">
            Delete?{" "}
            <button
              type="button"
              className="exports-item-confirm-yes"
              disabled={deletingId === item.job_id}
              onClick={onDeleteConfirm}
            >
              Yes
            </button>
            <button type="button" className="exports-item-confirm-no" onClick={onDeleteCancel}>
              No
            </button>
          </span>
        ) : (
          <button
            type="button"
            className="exports-item-delete"
            aria-label="Delete export"
            title="Delete export"
            onClick={onDeleteClick}
          >
            ×
          </button>
        )}
      </div>

      {(item.status === "running" || item.status === "pending") && displayProgress && (
        <div className="exports-item-progress">
          <ProgressBar
            fraction={displayProgress.fraction}
            label={stageLabel(displayProgress, item.format)}
            rateLabel={realtimeRateLabel(displayProgress)}
            etaS={displayProgress.eta_s}
            stage={displayProgress.stage}
            indeterminate={displayProgress.fraction == null}
            onCancel={onCancel}
          />
        </div>
      )}

      {item.status === "done" && item.download_url && (
        <div className="exports-item-done-row">
          <span className="exports-item-size">
            {item.size_bytes != null ? formatSize(item.size_bytes) : ""}
          </span>
          <a className="exports-item-download" href={item.download_url} download>
            Download
          </a>
        </div>
      )}

      {item.status === "missing" && (
        <div className="exports-item-error-row">
          <span className="exports-item-missing-label">File removed</span>
        </div>
      )}

      {item.status === "failed" && (
        <div className="exports-item-error-row">
          <span className="export-error">{item.message || "Export failed"}</span>
          <button
            type="button"
            className="exports-item-retry"
            disabled={retryingId === item.job_id}
            onClick={onRetry}
          >
            {retryingId === item.job_id ? "Retrying…" : "Retry"}
          </button>
        </div>
      )}

      {item.status === "cancelled" && (
        <div className="exports-item-error-row">
          <span className="export-error">
            {cancelledStageLabel(jobProgress ?? item.progress_snapshot, item.progress)} —
          </span>
          <button
            type="button"
            className="exports-item-retry"
            disabled={retryingId === item.job_id}
            title="Re-runs decode/encode; synthesized audio is reused"
            onClick={onRetry}
          >
            {retryingId === item.job_id ? "Resuming…" : "Resume"}
          </button>
        </div>
      )}
    </li>
  );
}

/** Formats a past export job's recorded speed for its settings label, or
 * `null` to omit it entirely. Exports always run at 1.0x now (see
 * `routers/exports.py::start_export`), so a `1.0×` badge on every row
 * would just be noise -- only shown for older jobs from before that
 * change, whose recorded speed differs. */
export function speedLabel(speed: number | null): string | null {
  if (speed == null || speed === 1.0) return null;
  return `${speed.toFixed(1)}×`;
}

function formatSize(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  return `${mb.toFixed(mb < 10 ? 1 : 0)} MB`;
}

function relativeTime(iso: string): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const diffMs = Date.now() - then;
  const MIN = 60_000;
  const HOUR = 3_600_000;
  const DAY = 86_400_000;
  if (Math.abs(diffMs) < MIN) return "just now";
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
  if (Math.abs(diffMs) < HOUR) return rtf.format(-Math.round(diffMs / MIN), "minute");
  if (Math.abs(diffMs) < DAY) return rtf.format(-Math.round(diffMs / HOUR), "hour");
  return rtf.format(-Math.round(diffMs / DAY), "day");
}
