import { useEffect, useState } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { ExportsPanel } from "./ExportsPanel";
import type { ExportListItem } from "../api/exports";
import type {
  ExportCancelledEvent,
  ExportDoneEvent,
  ExportFailedEvent,
  ExportFormat,
  Job,
} from "../api/types";
import "../exports.css";

/** Finds a past/running export among `items` (the doc's `ExportsPanel`
 * list) that matches the top form's current settings -- so "Start a new
 * export" can recognize a matching job already exists below instead of
 * blindly starting a redundant duplicate (see `ExportDialog`'s render:
 * a `done` match offers its download directly, a `running`/`pending` one
 * says so, and a `cancelled` one points at "Resume" below). Prefers a
 * `done` match over others -- a finished file already sitting there is
 * the most useful thing to surface -- then whichever running/pending/
 * cancelled row is newest (`items` is already ordered newest-first by
 * `GET /api/docs/{id}/exports`). Ignores `failed`/`missing` rows: those
 * aren't "already there" in any useful sense, so the normal Export button
 * stays available. */
export function findMatchingExport(
  items: ExportListItem[],
  settings: { format: ExportFormat; includeSkippable: boolean; engineId: string | null; voiceId: string | null },
): ExportListItem | null {
  const candidates = items.filter(
    (i) =>
      i.format === settings.format &&
      i.include_skippable === settings.includeSkippable &&
      i.engine_id === settings.engineId &&
      i.voice_id === settings.voiceId &&
      (i.status === "done" || i.status === "running" || i.status === "pending" || i.status === "cancelled"),
  );
  return candidates.find((i) => i.status === "done") ?? candidates[0] ?? null;
}

const WORDS_PER_MINUTE = 155;

// Rough real-time factors (synthesis compute time ÷ output audio duration)
// per engine, used only to turn "N words" into a "≈ N min" export-time
// hint below -- the API contract has no per-engine expected-duration
// field, so this is a small hardcoded table rather than something
// measured live. Kokoro runs on-GPU and fast.
const ENGINE_RTF: Record<string, number> = {
  kokoro: 0.02,
};
const DEFAULT_RTF = 0.3; // unknown/unlisted engine — rough middle-of-the-road guess

function estimateExportMinutes(
  totalWords: number | null | undefined,
  engineId: string | null | undefined,
): number | null {
  if (!totalWords || totalWords <= 0) return null;
  const audioSeconds = (totalWords / WORDS_PER_MINUTE) * 60;
  const rtf = ENGINE_RTF[engineId || ''] ?? DEFAULT_RTF;
  const minutes = Math.round((audioSeconds * rtf) / 60);
  return Math.max(1, minutes);
}

/** "Download audiobook" modal, opened from `PlayerBar` and from `Reader`'s
 * header button. Top section starts a new export
 * (`POST /api/docs/{id}/exports`), tracking progress purely from the doc's
 * SSE topic (`export.progress`/`export.done`/`export.failed`) — the initial
 * `GET /api/jobs/{id}` fetch right after creating the job just seeds the bar
 * in case the first SSE event arrives a beat later. Below that,
 * `ExportsPanel` lists every past/running export for this doc so a
 * finished (or still-running) file stays reachable after this form's own
 * job settles or the dialog is closed and reopened. */
export function ExportDialog({ onClose }: { onClose: () => void }) {
  const doc = useReaderStore((s) => s.currentDoc);
  const engines = useReaderStore((s) => s.engines);

  const [format, setFormat] = useState<ExportFormat>("m4b");
  const [includeSkippable, setIncludeSkippable] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [existingItems, setExistingItems] = useState<ExportListItem[] | null>(null);
  // Lets someone deliberately start a redundant export anyway (e.g. they
  // want a second copy) once `findMatchingExport` below has flagged one --
  // reset whenever the settings it was computed against change, so
  // switching format/options re-checks instead of leaving the override
  // stuck on.
  const [forceNew, setForceNew] = useState(false);

  useEscapeToClose(onClose);

  useEffect(() => {
    setForceNew(false);
  }, [format, includeSkippable]);

  const engine = engines.find((e) => e.id === doc?.engine_id);
  const voice = engine?.voices.find((v) => v.id === doc?.voice_id);
  const estimateMinutes = doc ? estimateExportMinutes(doc.total_words, doc.engine_id) : null;
  const matchingExport =
    doc && existingItems
      ? findMatchingExport(existingItems, {
          format,
          includeSkippable,
          engineId: doc.engine_id,
          voiceId: doc.voice_id,
        })
      : null;

  useEffect(() => {
    if (!doc || !job || job.status === "done" || job.status === "failed" || job.status === "cancelled") {
      return;
    }
    const jobId = job.id;
    const sub = subscribeToEvents(docEventsUrl(doc.id), {
      "export.done": (evt: ExportDoneEvent) => {
        if (evt.job_id !== jobId) return;
        setJob((j) => (j ? { ...j, status: "done", result_path: evt.result_path } : j));
      },
      "export.failed": (evt: ExportFailedEvent) => {
        if (evt.job_id !== jobId) return;
        setError(evt.error);
        setJob((j) => (j ? { ...j, status: "failed" } : j));
      },
      // The panel below is what surfaces "Cancelled -- Resume" -- this just
      // stops this effect's own subscription and lets the reset effect
      // below free the top form so a new export can be started.
      "export.cancelled": (evt: ExportCancelledEvent) => {
        if (evt.job_id !== jobId) return;
        setJob((j) => (j ? { ...j, status: "cancelled" } : j));
      },
    });
    return () => sub.close();
    // Only `doc.id` is used; depending on the whole `doc` would re-subscribe
    // on every position save, which replaces the object.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id, job]);

  // Once the top form's own job settles (finished, failed, or cancelled --
  // via the panel below or this dialog's own SSE handlers above), free the
  // form to start a new export rather than leaving it permanently disabled.
  // The finished/failed/cancelled job itself stays visible in `ExportsPanel`
  // below regardless.
  useEffect(() => {
    if (job && (job.status === "done" || job.status === "failed" || job.status === "cancelled")) {
      setJob(null);
    }
  }, [job]);

  if (!doc) return null;

  async function startExport() {
    if (!doc) return;
    setStarting(true);
    setError(null);
    try {
      const { job_id } = await api.createExport(doc.id, { format, include_skippable: includeSkippable });
      const initial = await api.getJob(job_id);
      setJob(initial);
    } catch (err) {
      setError(String(err));
    } finally {
      setStarting(false);
    }
  }

  const isDone = job?.status === "done";
  const isFailed = job?.status === "failed";
  const isSettled = isDone || isFailed || job?.status === "cancelled";

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal export-dialog export-dialog-wide" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>Download audiobook</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}>
            ×
          </button>
        </div>

        <h3 className="exports-panel-title">Start a new export</h3>

        <fieldset className="export-format" disabled={!!job}>
          <legend>Format</legend>
          <label>
            <input
              type="radio"
              name="export-format"
              value="m4b"
              checked={format === "m4b"}
              onChange={() => setFormat("m4b")}
            />
            M4B — chapters, best for audiobook apps
          </label>
          <label>
            <input
              type="radio"
              name="export-format"
              value="mp3"
              checked={format === "mp3"}
              onChange={() => setFormat("mp3")}
            />
            MP3 — widest compatibility
          </label>
        </fieldset>

        <p className="export-settings-note">
          Using {engine?.display_name ?? doc.engine_id ?? "the document's default engine"}
          {voice ? `, ${voice.name}` : ""} (1.0× — adjust speed in your audiobook app).
        </p>

        <label className="export-skippable">
          <input
            type="checkbox"
            checked={includeSkippable}
            disabled={!!job}
            onChange={(e) => setIncludeSkippable(e.target.checked)}
          />
          Include captions, footnotes, and tables
        </label>

        {!job && matchingExport && !forceNew && (
          <div className="export-existing-notice">
            {matchingExport.status === "done" && (
              <>
                <p>You already have a matching {format.toUpperCase()} export ready below.</p>
                {matchingExport.download_url && (
                  <a className="export-start" href={matchingExport.download_url} download>
                    Download
                  </a>
                )}
              </>
            )}
            {(matchingExport.status === "running" || matchingExport.status === "pending") && (
              <p>
                An export with these settings is already {matchingExport.status === "running" ? "running" : "queued"}{" "}
                below.
              </p>
            )}
            {matchingExport.status === "cancelled" && (
              <p>You have a cancelled export with these settings below — Resume it to pick up where it left off.</p>
            )}
            {matchingExport.status !== "running" && matchingExport.status !== "pending" && (
              <button type="button" className="export-existing-override" onClick={() => setForceNew(true)}>
                Start a new export anyway
              </button>
            )}
          </div>
        )}

        {!job && (!matchingExport || forceNew) && (
          <>
            <button className="export-start" onClick={() => void startExport()} disabled={starting}>
              {starting ? "Starting…" : "Export"}
            </button>
            {estimateMinutes != null && (
              <p className="export-estimate">≈ {estimateMinutes} min to generate</p>
            )}
          </>
        )}

        {job && !isSettled && (
          <p className="export-estimate">Export started — progress below</p>
        )}

        {error && !job && <div className="export-error">{error}</div>}

        <hr className="exports-panel-divider" />

        <ExportsPanel
          docId={doc.id}
          onStartedRetry={() => setJob(null)}
          pendingJobId={job && !isSettled ? job.id : null}
          onItemsChange={setExistingItems}
        />
      </div>
    </div>
  );
}
