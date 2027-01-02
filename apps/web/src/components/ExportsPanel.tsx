import { useEffect, useRef, useState } from "react";
import {
  Button,
  EmptyState,
  ErrorText,
  IconButton,
  IconLink,
  InlineConfirm,
  ItemRow,
  Menu,
  MenuItem,
  SectionTitle,
  TaskProgress,
  useDropdown,
} from "../ui";
import { useReaderStore } from "../store/reader";
import { voiceNames } from "../store/recordings";
import * as api from "../api/client";
import { docEventsUrl, globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useJobProgress, type JobSnapshot } from "../player/useJobProgress";
import { CoverThumb } from "./CoverThumb";
import { phoneBridge, type PhoneDeviceStatus } from "../lib/desktop";
import type { Engine } from "../api/types";
import type { ExportListItem, ProgressSnapshot } from "../api/exports";
import type { ExportCancelledEvent, ExportDoneEvent, ExportFailedEvent, ExportProgressEvent } from "../api/types";
import { formatBytes } from "../lib/format";
import { errorMessage } from "../lib/useAsyncAction";
import { Icon } from "../ui/icons";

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
  // Held while another app fills the graphics card: the message says why.
  if (stage === "waiting" && snapshot.message) return snapshot.message;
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

/** Paired phones (desktop app only), kept current from the bridge's status
 * events. Empty outside the desktop app or with no phone paired. */
function usePairedPhones(): PhoneDeviceStatus[] {
  const [phones, setPhones] = useState<PhoneDeviceStatus[]>([]);
  useEffect(() => {
    const bridge = phoneBridge();
    if (!bridge) return;
    let alive = true;
    const refresh = () => {
      bridge
        .status()
        .then((st) => alive && setPhones(st.devices))
        .catch(() => undefined);
    };
    const unsubscribe = bridge.onStatus((ev) => {
      if (ev.type === "connected" || ev.type === "disconnected" || ev.type === "paired") refresh();
    });
    refresh();
    return () => {
      alive = false;
      unsubscribe();
    };
  }, []);
  return phones;
}

/** "Send to phone" button (a small menu when several phones are paired) with
 * an inline result message. */
function SendToPhone({ exportId, phones }: { exportId: string; phones: PhoneDeviceStatus[] }) {
  const menu = useDropdown();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function send(phone: PhoneDeviceStatus): Promise<void> {
    menu.close();
    setBusy(true);
    setMessage(null);
    try {
      await phoneBridge()?.sendToPhone(phone.id, exportId);
      setMessage(
        phone.connected
          ? `Sent to ${phone.name}`
          : `Queued — it'll arrive when ${phone.name} connects`,
      );
    } catch {
      setMessage(`Could not send to ${phone.name}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <span className="exports-item-phone" ref={menu.wrapRef}>
      <IconButton
        ref={menu.triggerRef}
        className="exports-icon-btn"
        label="Send to phone"
        title="Send to phone"
        disabled={busy}
        aria-haspopup={phones.length > 1 ? "menu" : undefined}
        aria-expanded={phones.length > 1 ? menu.open : undefined}
        onClick={() => (phones.length === 1 ? void send(phones[0]) : menu.toggle())}
      >
        <IconPhone />
        <span className="exports-sr">Send to phone</span>
      </IconButton>
      {menu.open && (
        <Menu className="exports-item-phone-menu" label="Send to phone" onClose={menu.close}>
          {phones.map((p) => (
            <MenuItem key={p.id} onSelect={() => void send(p)}>
              {p.name}
            </MenuItem>
          ))}
        </Menu>
      )}
      {message && (
        <span className="exports-item-phone-msg" role="status">
          {message}
        </span>
      )}
    </span>
  );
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
  const phones = usePairedPhones();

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

  // Mirrors `items` so SSE handlers can inspect current state without
  // running side effects inside a `setItems` updater (StrictMode double-invokes those).
  const itemsRef = useRef<ExportListItem[] | null>(null);
  itemsRef.current = items;
  // Monotonic request counter: only the newest `refresh()` may apply its
  // result, so out-of-order or previous-doc responses are dropped.
  const refreshSeq = useRef(0);

  async function refresh(): Promise<void> {
    const seq = ++refreshSeq.current;
    try {
      const list = await api.listExports(docId);
      if (seq !== refreshSeq.current) return;
      setItems(list);
      setError(null);
    } catch (err) {
      if (seq !== refreshSeq.current) return;
      setError(errorMessage(err));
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
        if (!itemsRef.current?.some((i) => i.job_id === evt.job_id)) {
          void refresh(); // a job started elsewhere (e.g. the form above) -- pick it up
          return;
        }
        setItems((prev) => {
          if (!prev) return prev;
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
      "export.cancelled": (_evt: ExportCancelledEvent) => void refresh(),
    });
    // A drive that came or went: a file on it can be there again.
    const drives = subscribeToEvents(globalEventsUrl(), {
      "storage.changed": (evt: { reason?: string }) => {
        if (evt.reason === "locations") void refresh();
      },
    });
    return () => {
      sub.close();
      drives.close();
    };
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
        // The book may play in several voices by now.
        ...(!item.mix_id && { one_voice: true }),
        // Without these a retry would make the whole book.
        ...(item.chapter_ids && { chapter_ids: item.chapter_ids }),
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
      // The new export takes the place of the stopped one. If that one can't
      // be removed it just stays in the list.
      await api.deleteExport(item.job_id).catch(() => {});
      onStartedRetry?.();
      await refresh();
    } catch (err) {
      setError(errorMessage(err));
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
      setError(errorMessage(err));
    }
  }

  async function confirmDelete(jobId: string): Promise<void> {
    setDeletingId(jobId);
    try {
      await api.deleteExport(jobId);
      setItems((prev) => (prev ? prev.filter((i) => i.job_id !== jobId) : prev));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setDeletingId(null);
      setConfirmingId(null);
    }
  }

  if (items === null) {
    return (
      <div className="exports-panel">
        <SectionTitle size="label">Your exports</SectionTitle>
        <EmptyState role="status">Loading…</EmptyState>
      </div>
    );
  }

  return (
    <div className="exports-panel">
      <SectionTitle size="label">Your exports</SectionTitle>
      {error && <ErrorText as="div">{error}</ErrorText>}
      {items.length === 0 ? (
        <EmptyState>No exports yet.</EmptyState>
      ) : (
        <ul className="exports-list">
          {items.map((item) => (
            <ExportItemRow
              key={item.job_id}
              docId={docId}
              item={item}
              engines={engines}
              phones={phones}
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
  phones,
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
  phones: PhoneDeviceStatus[];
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
  const { engine, voice } = voiceNames(item, engines);
  const settingsLabel = [engine, item.mix_id ? "Several voices" : voice, playbackSpeedLabel(item.speed)]
    .filter(Boolean)
    .join(" · ");

  const jobProgress = useJobProgress(
    docId,
    item.job_id,
    initialProgress,
    // Finished/failed rows never show progress -- don't poll or subscribe.
    item.status === "running",
  );
  const displayProgress = item.status === "running" ? jobProgress : null;
  const [confirmingCancel, setConfirmingCancel] = useState(false);

  const title = [(item.format ?? "?").toUpperCase(), item.chapters_label, relativeTime(item.created_at) || null]
    .filter(Boolean)
    .join(" · ");
  const meta = [
    settingsLabel || null,
    item.status === "done" && !isDelivered(item) && item.size_bytes != null ? formatBytes(item.size_bytes) : null,
  ]
    .filter(Boolean)
    .join(" · ");
  const canDownload = item.status === "done" && !isDelivered(item) && !!item.download_url;

  return (
    <li className={`exports-item exports-item-${item.status}`}>
      <ItemRow
        as="div"
        cover={<CoverThumb size="md" docId={docId} src={api.docCoverUrl(docId)} hasCover />}
        title={title}
        meta={meta || undefined}
        trailing={
          <span className="exports-item-actions">
          {canDownload && (
            <IconLink className="exports-icon-btn" href={item.download_url ?? undefined} download title="Download" label="Download">
              <IconDownload />
            </IconLink>
          )}
          {canDownload && phones.length > 0 && <SendToPhone exportId={item.job_id} phones={phones} />}
          {confirmingId === item.job_id ? (
            <InlineConfirm
                label="Delete this export"
                confirmLabel="Delete"
                disabled={deletingId === item.job_id}
                onConfirm={onDeleteConfirm}
                onCancel={onDeleteCancel}
              >
                Delete?
              </InlineConfirm>
            ) : (
            <IconButton
              className="exports-icon-btn exports-item-delete"
              label="Delete export"
              title="Delete export"
              onClick={onDeleteClick}
            >
              <IconTrash />
            </IconButton>
          )}
          </span>
        }
      />

      {(item.status === "running" || item.status === "pending") && displayProgress && (
        <div className="exports-item-progress">
          <TaskProgress
            fraction={displayProgress.fraction}
            label={stageLabel(displayProgress, item.format)}
            rateLabel={realtimeRateLabel(displayProgress)}
            etaS={displayProgress.eta_s}
            stage={displayProgress.stage}
            indeterminate={displayProgress.fraction == null}
            onCancel={() => setConfirmingCancel(true)}
          />
          {confirmingCancel && (
            <InlineConfirm
              className="exports-item-cancel-confirm"
              label="Stop the export?"
              confirmLabel="Stop export"
              cancelLabel="Keep going"
              onConfirm={() => {
                setConfirmingCancel(false);
                onCancel();
              }}
              onCancel={() => setConfirmingCancel(false)}
            >
              Stop the export?{" "}
              {displayProgress.done != null && displayProgress.total != null
                ? `${Math.round(displayProgress.done).toLocaleString("en-US")} of ${Math.round(displayProgress.total).toLocaleString("en-US")} parts done; `
                : ""}
              finished parts are kept.
            </InlineConfirm>
          )}
        </div>
      )}

      {item.status === "pending" && item.message && (
        <div className="exports-item-error-row">
          <span className="exports-item-missing-label">{item.message}</span>
          <Button size="sm" className="exports-item-retry" onClick={onCancel}>
            Cancel
          </Button>
        </div>
      )}

      {isDelivered(item) && (
        <div className="exports-item-error-row">
          <span className="exports-item-missing-label">On your phone · removed from this computer</span>
        </div>
      )}

      {item.status === "missing" && !isDelivered(item) && (
        <div className="exports-item-error-row">
          <span className="exports-item-missing-label">{item.away ? "On a drive that isn’t connected" : "File removed"}</span>
        </div>
      )}

      {item.status === "failed" && (
        <div className="exports-item-error-row">
          <ErrorText as="span" role="note">{item.message || "Export failed"}</ErrorText>
          <Button
            size="sm"
            className="exports-item-retry"
            disabled={retryingId === item.job_id}
            onClick={onRetry}
          >
            {retryingId === item.job_id ? "Retrying…" : "Retry"}
          </Button>
        </div>
      )}

      {item.status === "cancelled" && (
        <div className="exports-item-error-row">
          <span className="exports-item-missing-label">
            {cancelledStageLabel(jobProgress ?? item.progress_snapshot, item.progress)} —
          </span>
          <Button
            size="sm"
            className="exports-item-retry"
            disabled={retryingId === item.job_id}
            title="Re-runs decode/encode; synthesized audio is reused"
            onClick={onRetry}
          >
            {retryingId === item.job_id ? "Resuming…" : "Resume"}
          </Button>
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
const IconDownload = () => (
  <Icon weight={1.6}>
    <path d="M8 2.5v7.5M4.8 7.2L8 10.4l3.2-3.2M3 13h10" />
  </Icon>
);
const IconPhone = () => (
  <Icon weight={1.6}>
    <rect x="4.5" y="1.8" width="7" height="12.4" rx="1.6" />
    <path d="M7 12h2" />
  </Icon>
);
const IconTrash = () => (
  <Icon weight={1.6}>
    <path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.6 8.5h5.8l.6-8.5M7 7v4M9 7v4" />
  </Icon>
);

export function playbackSpeedLabel(speed: number | null): string | null {
  if (speed == null || speed === 1.0) return null;
  return `${speed.toFixed(1)}×`;
}

/** The phone has this export and the PC copy was removed (audio-retention
 * plan): `status: "delivered"`, or `delivered_at` with the file gone. */
export function isDelivered(item: ExportListItem): boolean {
  return (
    (item.status as string) === "delivered" ||
    (item.delivered_at != null && item.file_present === false)
  );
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
