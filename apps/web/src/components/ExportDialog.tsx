import { useEffect, useState } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import type {
  ExportDoneEvent,
  ExportFailedEvent,
  ExportFormat,
  ExportProgressEvent,
  Job,
} from "../api/types";

/** Export-to-audiobook modal, opened from `PlayerBar`. Kicks off
 * `POST /api/docs/{id}/exports`, then tracks progress purely from the doc's
 * SSE topic (`export.progress`/`export.done`/`export.failed`) — the initial
 * `GET /api/jobs/{id}` fetch right after creating the job just seeds the bar
 * in case the first SSE event arrives a beat later. */
export function ExportDialog({ onClose }: { onClose: () => void }) {
  const doc = useReaderStore((s) => s.currentDoc);
  const engines = useReaderStore((s) => s.engines);

  const [format, setFormat] = useState<ExportFormat>("m4b");
  const [includeSkippable, setIncludeSkippable] = useState(false);
  const [job, setJob] = useState<Job | null>(null);
  const [progress, setProgress] = useState(0);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);

  const engine = engines.find((e) => e.id === doc?.engine_id);
  const voice = engine?.voices.find((v) => v.id === doc?.voice_id);

  useEffect(() => {
    if (!doc || !job || job.status === "done" || job.status === "failed") return;
    const jobId = job.id;
    const sub = subscribeToEvents(docEventsUrl(doc.id), {
      "export.progress": (evt: ExportProgressEvent) => {
        if (evt.job_id !== jobId) return;
        setProgress(evt.progress);
        setMessage(evt.message);
      },
      "export.done": (evt: ExportDoneEvent) => {
        if (evt.job_id !== jobId) return;
        setProgress(100);
        setMessage("done");
        setJob((j) => (j ? { ...j, status: "done", result_path: evt.result_path } : j));
      },
      "export.failed": (evt: ExportFailedEvent) => {
        if (evt.job_id !== jobId) return;
        setError(evt.error);
        setJob((j) => (j ? { ...j, status: "failed" } : j));
      },
    });
    return () => sub.close();
  }, [doc, job]);

  if (!doc) return null;

  async function startExport() {
    if (!doc) return;
    setStarting(true);
    setError(null);
    try {
      const { job_id } = await api.createExport(doc.id, { format, include_skippable: includeSkippable });
      const initial = await api.getJob(job_id);
      setJob(initial);
      setProgress(initial.progress);
      setMessage(initial.message);
    } catch (err) {
      setError(String(err));
    } finally {
      setStarting(false);
    }
  }

  const isDone = job?.status === "done";
  const isFailed = job?.status === "failed";

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal export-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>Export audiobook</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}>
            ×
          </button>
        </div>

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
          {voice ? `, ${voice.name}` : ""} at {doc.speed.toFixed(1)}×.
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

        {!job && (
          <button className="export-start" onClick={() => void startExport()} disabled={starting}>
            {starting ? "Starting…" : "Export"}
          </button>
        )}

        {job && (
          <div className="export-progress">
            <div className="export-progress-bar">
              <div
                className="export-progress-bar-fill"
                style={{ width: `${Math.min(Math.max(progress, 0), 100)}%` }}
              />
            </div>
            <span className="export-progress-label">
              {isFailed ? error ?? "Export failed" : message ?? job.message ?? "…"}
            </span>
          </div>
        )}

        {isDone && job?.result_path && (
          <a className="export-download" href={api.exportDownloadUrl(job.id)}>
            Download {format.toUpperCase()}
          </a>
        )}

        {isFailed && (
          <button className="export-retry" onClick={() => setJob(null)}>
            Try again
          </button>
        )}

        {error && !job && <div className="export-error">{error}</div>}
      </div>
    </div>
  );
}
