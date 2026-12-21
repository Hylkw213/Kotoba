import { useEffect, useMemo, useState } from "react";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { exportChapters } from "../lib/exportChapters";
import { formatChapterLength } from "./chapterLengths";
import { ExportsPanel } from "./ExportsPanel";
import type { ExportListItem } from "../api/exports";
import type {
  ExportCancelledEvent,
  ExportDoneEvent,
  ExportFailedEvent,
  ExportFormat,
  Job,
} from "../api/types";
import { IconClose } from "./modalIcons";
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
  settings: {
    format: ExportFormat;
    includeSkippable: boolean;
    engineId: string | null;
    voiceId: string | null;
    /** The selected chapters in book order; null = whole book. */
    chapterIds: string[] | null;
    /** Which part plays in which voice; null = one voice. */
    mixId?: string | null;
  },
): ExportListItem | null {
  const candidates = items.filter(
    (i) =>
      i.format === settings.format &&
      i.include_skippable === settings.includeSkippable &&
      i.engine_id === settings.engineId &&
      i.voice_id === settings.voiceId &&
      (i.mix_id ?? null) === (settings.mixId ?? null) &&
      (i.chapter_ids ?? null)?.join("\n") === settings.chapterIds?.join("\n") &&
      (i.status === "done" || i.status === "running" || i.status === "pending" || i.status === "cancelled"),
  );
  return candidates.find((i) => i.status === "done") ?? candidates[0] ?? null;
}

// Rough real-time factors (synthesis compute time ÷ output audio duration)
// per engine, used only to turn audio length into a "≈ N min" export-time
// hint below -- the API contract has no per-engine expected-duration
// field, so this is a small hardcoded table rather than something
// measured live. Kokoro runs on-GPU and fast.
const ENGINE_RTF: Record<string, number> = {
  kokoro: 0.02,
};
const DEFAULT_RTF = 0.3; // unknown/unlisted engine — rough middle-of-the-road guess

/** Only audio that doesn't exist yet takes time to speak of. */
function estimateExportMinutes(audioSeconds: number, engineId: string | null | undefined): number {
  const rtf = ENGINE_RTF[engineId || ''] ?? DEFAULT_RTF;
  const minutes = Math.round((audioSeconds * rtf) / 60);
  return Math.max(1, minutes);
}

/** "Export audiobook" modal, opened from `PlayerBar` and from `Reader`'s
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
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const skipCredits = useReaderStore((s) => s.settings?.skip_credits ?? true);
  const durations = useAudioStore((s) => s.chunkDurationsS);
  // What is left OUT, so the whole book stays selected by default.
  const [deselected, setDeselected] = useState<ReadonlySet<string>>(new Set());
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

  // A book in several voices: exported as it plays, or in its own voice.
  const [mix, setMix] = useState<api.MixedVoices | null>(null);
  const [oneVoice, setOneVoice] = useState(false);
  const docId = doc?.id;
  useEffect(() => {
    let live = true;
    setMix(null);
    if (docId) api.getMixedVoices(docId).then((m) => live && setMix(m)).catch(() => {});
    return () => {
      live = false;
    };
  }, [docId, doc?.voice_id, doc?.engine_id]);
  const mixed = !!mix?.mix_id;

  useEscapeToClose(onClose);

  useEffect(() => {
    setForceNew(false);
  }, [format, includeSkippable, deselected, oneVoice]);

  const engine = engines.find((e) => e.id === doc?.engine_id);
  const voice = engine?.voices.find((v) => v.id === doc?.voice_id);
  const chapters = useMemo(
    () => (doc && text ? exportChapters(text, chunks, durations, doc, { includeSkippable, skipCredits }) : []),
    [doc, text, chunks, durations, includeSkippable, skipCredits],
  );
  const selected = chapters.filter((c) => !deselected.has(c.id));
  const allSelected = selected.length === chapters.length;
  const chapterIds = allSelected ? null : selected.map((c) => c.id);
  const nothingSelected = chapters.length > 0 && selected.length === 0;
  const lengthS = selected.reduce((sum, c) => sum + c.seconds, 0);
  const estimateMinutes = estimateExportMinutes(
    selected.reduce((sum, c) => sum + c.missingSeconds, 0) + (mixed && oneVoice && allSelected ? mix.remake_seconds : 0),
    doc?.engine_id,
  );
  const matchingExport =
    doc && existingItems
      ? findMatchingExport(existingItems, {
          format,
          includeSkippable,
          engineId: doc.engine_id ?? null,
          voiceId: doc.voice_id ?? null,
          chapterIds,
          mixId: oneVoice ? null : mix?.mix_id,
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
      const { job_id } = await api.createExport(doc.id, {
        format,
        include_skippable: includeSkippable,
        ...(mixed && oneVoice && { one_voice: true }),
        ...(chapterIds && { chapter_ids: chapterIds }),
      });
      const initial = await api.getJob(job_id);
      setJob(initial);
    } catch (err) {
      setError(String(err));
    } finally {
      setStarting(false);
    }
  }

  function toggleChapter(id: string) {
    setDeselected((prev) => {
      const next = new Set(prev);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  const isDone = job?.status === "done";
  const isFailed = job?.status === "failed";
  const isSettled = isDone || isFailed || job?.status === "cancelled";

  const showExportButton = !job && (!matchingExport || forceNew);
  const formatNote =
    format === "m4b" ? "Chapters, best for audiobook apps" : "Widest compatibility";

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal export-dialog export-dialog-wide"
        role="dialog"
        aria-modal="true"
        aria-label="Export audiobook"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>Export audiobook</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}>
            <IconClose />
          </button>
        </div>

        <div className="export-body">
          <div className="export-option">
            <div className="export-option-text">
              <span className="export-option-label" id="export-format-label">
                Format
              </span>
              <span className="export-option-desc">{formatNote}</span>
            </div>
            <fieldset className="export-segmented" disabled={!!job} aria-labelledby="export-format-label">
              <label className={format === "m4b" ? "selected" : ""}>
                <input
                  type="radio"
                  name="export-format"
                  value="m4b"
                  checked={format === "m4b"}
                  onChange={() => setFormat("m4b")}
                />
                M4B
              </label>
              <label className={format === "mp3" ? "selected" : ""}>
                <input
                  type="radio"
                  name="export-format"
                  value="mp3"
                  checked={format === "mp3"}
                  onChange={() => setFormat("mp3")}
                />
                MP3
              </label>
            </fieldset>
          </div>

          <div className="export-option">
            <div className="export-option-text">
              <span className="export-option-label" id="export-voice-label">
                Voice
              </span>
              <span className="export-option-desc">
                {mixed && oneVoice && mix.remake_parts > 0
                  ? `${mix.remake_parts === 1 ? "1 part is" : `${mix.remake_parts} parts are`} made again for the file. The book keeps its voices.`
                  : "Speed 1.0× — adjust it in your audiobook app"}
              </span>
            </div>
            {mixed ? (
              <fieldset className="export-segmented" disabled={!!job} aria-labelledby="export-voice-label">
                {[
                  { one: false, label: "As you hear it" },
                  { one: true, label: `Only ${voice?.name ?? "one voice"}` },
                ].map(({ one, label }) => (
                  <label key={label} className={oneVoice === one ? "selected" : ""}>
                    <input type="radio" name="export-voice" checked={oneVoice === one} onChange={() => setOneVoice(one)} />
                    {label}
                  </label>
                ))}
              </fieldset>
            ) : (
              <span className="export-option-value">
                {engine?.display_name ?? doc.engine_id ?? "Default engine"}
                {voice ? ` · ${voice.name}` : ""}
              </span>
            )}
          </div>

          <label className="export-option export-skippable">
            <div className="export-option-text">
              <span className="export-option-label">Captions, footnotes and tables</span>
              <span className="export-option-desc">Read them aloud as part of the audio</span>
            </div>
            <input
              type="checkbox"
              checked={includeSkippable}
              disabled={!!job}
              onChange={(e) => setIncludeSkippable(e.target.checked)}
            />
          </label>

          {chapters.length > 1 && (
            <details className="export-chapters">
              <summary className="export-option">
                <span className="export-option-text">
                  <span className="export-option-label">Chapters</span>
                  <span className="export-option-desc">Choose which ones to export</span>
                </span>
                <span className="export-option-value">
                  {allSelected ? "Whole book" : `${selected.length} of ${chapters.length}`}
                </span>
              </summary>
              <fieldset disabled={!!job} aria-label="Chapters to export">
                <div className="export-chapters-all">
                  <button type="button" disabled={allSelected} onClick={() => setDeselected(new Set())}>
                    Select all
                  </button>
                  <button
                    type="button"
                    disabled={nothingSelected}
                    onClick={() => setDeselected(new Set(chapters.map((c) => c.id)))}
                  >
                    Select none
                  </button>
                </div>
                <ul className="export-chapters-list">
                  {chapters.map((c) => (
                    <li key={c.id}>
                      <label>
                        <input type="checkbox" checked={!deselected.has(c.id)} onChange={() => toggleChapter(c.id)} />
                        <span className="export-chapters-title">
                          {c.position}. {c.title || "Untitled"}
                        </span>
                        <span className="export-chapters-length">{formatChapterLength(c.seconds)}</span>
                      </label>
                    </li>
                  ))}
                </ul>
              </fieldset>
            </details>
          )}

          {!job && matchingExport && !forceNew && (
            <div className="export-existing-notice">
              {matchingExport.status === "done" && (
                <p>You already have a matching {format.toUpperCase()} export ready below.</p>
              )}
              {(matchingExport.status === "running" || matchingExport.status === "pending") && (
                <p>
                  An export with these settings is already{" "}
                  {matchingExport.status === "running" ? "running" : "queued"} below.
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

          {showExportButton && nothingSelected && <p className="export-estimate">Select at least one chapter</p>}
          {showExportButton && lengthS > 0 && (
            <p className="export-estimate">
              {formatChapterLength(lengthS)} of audio · about {estimateMinutes} min to export
            </p>
          )}

          {job && !isSettled && <p className="export-estimate">Export started — progress below</p>}

          {error && !job && <div className="export-error">{error}</div>}

          <ExportsPanel
            docId={doc.id}
            onStartedRetry={() => setJob(null)}
            pendingJobId={job && !isSettled ? job.id : null}
            onItemsChange={setExistingItems}
          />
        </div>

        <div className="export-footer">
          <button type="button" className="export-cancel" onClick={onClose}>
            Cancel
          </button>
          {!job && matchingExport && !forceNew && matchingExport.status === "done" && matchingExport.download_url ? (
            <a className="export-start" href={matchingExport.download_url} download>
              Export
            </a>
          ) : (
            <button
              type="button"
              className="export-start"
              onClick={() => void startExport()}
              disabled={starting || !showExportButton || nothingSelected}
            >
              {starting ? "Starting…" : "Export"}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
