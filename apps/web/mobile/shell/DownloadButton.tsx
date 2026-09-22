/**
 * Per-book download control: trigger/resume a download, show its
 * progress (synthesis-waiting, then chunk-by-chunk caching), cancel it,
 * and afterward show real coverage ("Chapters 1-9 of 13") read back from
 * actual Cache Storage presence -- never a manifest flag alone (see
 * `offline/download.ts`'s file comment). All the actual logic (URL
 * marking, verification, resume-delta, coverage math) lives there; this
 * component is the thin, stateful React wrapper: it owns the
 * `AbortController` for cancel, polls `getBookCoverage` for the
 * at-rest display, and re-renders as `downloadBook`'s `onProgress`
 * callback fires.
 *
 * One `DownloadDeps` connection (IndexedDB + two Cache Storage handles)
 * is opened once per mounted button and reused for both the coverage
 * read on mount and any download this instance starts -- `openDownloadDeps`
 * (in `offline/download.ts`) is the one place that touches
 * `caches`/`indexedDB` directly.
 */

import { useEffect, useRef, useState } from "react";
import type { Document } from "../../src/api/types";
import {
  clearBookDownload,
  describeChapterCoverage,
  downloadBook,
  getBookCoverage,
  openDownloadDeps,
  tripleFromDocument,
  type BookCoverageResult,
  type DownloadDeps,
  type DownloadOutcome,
  type DownloadProgress,
} from "../offline/download";

type ButtonPhase = "idle" | "loading-coverage" | DownloadProgress["phase"];

function coverageLabel(coverage: BookCoverageResult | null): string {
  if (!coverage) return "Not downloaded";
  const pct = Math.round(coverage.coverage.fraction * 100);
  const chapters = describeChapterCoverage(coverage.coverage.chapters);
  if (coverage.coverage.totalChunks === 0) return "Nothing to download";
  return `${pct}% downloaded -- ${chapters}`;
}

/** What the status line says.
 *
 * There are deliberately TWO sources of truth for "how much of this book
 * is on the device", and this picks the right one for the moment:
 *
 *  - At rest, `coverage` -- derived from real Cache Storage keys by
 *    `getBookCoverage`, never from the manifest. That is the honest
 *    answer, and the one that must survive Chrome silently evicting the
 *    origin's storage.
 *  - DURING a run, the live `progress` the download reports as it goes.
 *    `coverage` is only recomputed on mount and once a run finishes, so
 *    using it here left the percentage frozen at its starting value while
 *    the bar beside it climbed -- reported from a phone as "the bar moves
 *    but the number is stuck at 9%". Recomputing coverage per flush would
 *    mean re-enumerating every cache key on a phone, repeatedly, to
 *    restate something the run already knows.
 */
function statusLabel(
  phase: ButtonPhase,
  coverage: BookCoverageResult | null,
  progress: DownloadProgress | null,
): string {
  if (phase === "loading-coverage") return "Checking offline status...";
  if (progress && progress.chunksTotal > 0 && (phase === "downloading" || phase === "waiting-for-synthesis")) {
    const pct = Math.round((progress.chunksDownloaded / progress.chunksTotal) * 100);
    return `${pct}% downloaded -- ${progress.chunksDownloaded} of ${progress.chunksTotal} sections`;
  }
  return coverageLabel(coverage);
}

function actionLabel(phase: ButtonPhase, hasCoverage: boolean, complete: boolean): string {
  if (phase === "downloading" || phase === "starting") return "Cancel";
  if (phase === "waiting-for-synthesis") return "Cancel (waiting for synthesis)";
  if (complete) return "Downloaded";
  if (hasCoverage) return "Resume download";
  return "Download for offline";
}

export function DownloadButton({ doc }: { doc: Document }) {
  const [phase, setPhase] = useState<ButtonPhase>("loading-coverage");
  const [progress, setProgress] = useState<DownloadProgress | null>(null);
  const [coverage, setCoverage] = useState<BookCoverageResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const depsRef = useRef<DownloadDeps | null>(null);
  const controllerRef = useRef<AbortController | null>(null);
  // Guards a coverage refresh landing after this component unmounted (or
  // after the doc it's showing changed) -- same "ignore a stale async
  // result" idiom `store/reader.ts`'s own async actions use.
  const aliveRef = useRef(true);

  async function ensureDeps(): Promise<DownloadDeps> {
    if (!depsRef.current) depsRef.current = await openDownloadDeps(doc.id);
    return depsRef.current;
  }

  async function refreshCoverage(): Promise<void> {
    try {
      const deps = await ensureDeps();
      const result = await getBookCoverage(doc.id, deps);
      if (!aliveRef.current) return;
      setCoverage(result);
      // `result.downloadState` is a PERSISTED fact about the last attempt
      // (possibly from a killed/previous session) -- shown via
      // `coverageLabel`/`actionLabel`'s "Resume download" wording, but it
      // must NOT flip this component into the "active, Cancel button"
      // state on its own. Only an `onProgress` callback from a
      // `downloadBook` call THIS instance actually started does that --
      // see `handleStart`.
      setPhase("idle");
    } catch (err) {
      if (!aliveRef.current) return;
      setError(err instanceof Error ? err.message : String(err));
      setPhase("idle");
    }
  }

  useEffect(() => {
    aliveRef.current = true;
    void refreshCoverage();
    return () => {
      aliveRef.current = false;
      controllerRef.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc.id]);

  async function handleStart(): Promise<void> {
    setError(null);
    const triple = tripleFromDocument(doc);
    if (!triple) {
      setError("Choose an engine and voice for this book before downloading it.");
      return;
    }
    const deps = await ensureDeps();
    const controller = new AbortController();
    controllerRef.current = controller;
    setPhase("starting");

    let outcome: DownloadOutcome;
    try {
      outcome = await downloadBook(doc.id, deps, {
        signal: controller.signal,
        onProgress: (p) => {
          if (!aliveRef.current) return;
          setPhase(p.phase);
          setProgress(p);
        },
      });
    } finally {
      controllerRef.current = null;
    }

    if (!aliveRef.current) return;
    if (!outcome.ok && outcome.error && outcome.error !== "cancelled") setError(outcome.error);
    await refreshCoverage();
  }

  function handleCancel(): void {
    controllerRef.current?.abort();
  }

  async function handleStartFresh(): Promise<void> {
    setError(null);
    const deps = await ensureDeps();
    await clearBookDownload(doc.id, deps);
    if (!aliveRef.current) return;
    await refreshCoverage();
    await handleStart();
  }

  const isActive = phase === "starting" || phase === "downloading" || phase === "waiting-for-synthesis";
  const complete = coverage != null && coverage.coverage.fraction >= 1 && coverage.coverage.totalChunks > 0;

  const progressPct =
    progress && progress.chunksTotal > 0 ? Math.round((progress.chunksDownloaded / progress.chunksTotal) * 100) : null;

  return (
    <div className="mobile-download">
      <div className="mobile-download-status">
        {statusLabel(phase, coverage, progress)}
        {coverage?.stale && (
          <span className="mobile-download-stale" title="The book changed on the server since this was downloaded">
            {" "}
            -- stale, re-download recommended
          </span>
        )}
      </div>

      {isActive && progressPct !== null && (
        <div className="mobile-download-progress-track">
          <div className="mobile-download-progress-fill" style={{ width: `${progressPct}%` }} />
        </div>
      )}
      {phase === "waiting-for-synthesis" && (
        <div className="mobile-download-message">Waiting for the server to finish generating audio...</div>
      )}

      {error && (
        <div className="mobile-download-error" role="alert">
          {error}
        </div>
      )}

      <div className="mobile-download-actions">
        <button
          type="button"
          className="mobile-download-button"
          disabled={phase === "loading-coverage" || (complete && !isActive)}
          onClick={() => void (isActive ? handleCancel() : handleStart())}
        >
          {actionLabel(phase, coverage != null, complete)}
        </button>
        {coverage?.stale && !isActive && (
          <button type="button" className="mobile-download-button mobile-download-refresh" onClick={() => void handleStartFresh()}>
            Start fresh
          </button>
        )}
      </div>
    </div>
  );
}
