import { useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import type { FailedPart, GenerationItem, LogsLocation } from "../api/types";
import { getDesktopBridge } from "../lib/desktop";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { IconClose } from "./modalIcons";

/** The plain-text report "Copy report" puts on the clipboard: enough to
 * file an issue without opening the log folder first. */
export function buildFailureReport({
  item,
  parts,
  location,
}: {
  item: GenerationItem;
  parts: FailedPart[];
  location: LogsLocation | null;
}): string {
  const lines = [
    "Kotoba: parts that couldn't be prepared",
    `App version: ${location?.version ?? "unknown"}`,
    `Engine: ${item.engine_id ?? "unknown"}, voice: ${item.voice_id ?? "unknown"}`,
    `Book: ${item.title} (${item.doc_id})`,
    `${item.failed} of ${item.total} parts failed, ${item.ready} prepared`,
  ];
  if (location?.dir) lines.push(`Logs: ${location.dir}`);
  for (const p of parts) {
    lines.push(
      "",
      `Part ${p.index + 1}${p.chapter_title ? `, ${p.chapter_title}` : ""} (${p.chunk_id}), ${p.attempts} ${p.attempts === 1 ? "attempt" : "attempts"}${p.updated_at ? `, ${p.updated_at}` : ""}`,
      `Text: ${p.text.replace(/\s+/g, " ").trim()}`,
      `Error: ${p.error ?? "no error recorded"}`,
    );
  }
  return lines.join("\n");
}

async function writeClipboard(text: string): Promise<void> {
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("Copy isn't available here");
}

/** "Details" for a book under "Couldn't finish": every failed part with its
 * error, a copyable report, and a way to reach the log files. */
export function FailedPartsDialog({ item, onClose }: { item: GenerationItem; onClose: () => void }) {
  useEscapeToClose(onClose);
  const [parts, setParts] = useState<FailedPart[] | null>(null);
  const [location, setLocation] = useState<LogsLocation | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [status, setStatus] = useState<string>("");
  const copyRef = useRef<HTMLButtonElement>(null);
  const bridge = getDesktopBridge();
  const canOpen = typeof bridge?.openLogFolder === "function";

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        setParts(await api.getSynthesisFailures(item.doc_id));
      } catch (err) {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : String(err));
      }
    })();
    void api
      .getLogsLocation()
      .then((l) => !cancelled && setLocation(l))
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [item.doc_id]);

  useEffect(() => {
    copyRef.current?.focus();
  }, []);

  async function copy(): Promise<void> {
    try {
      await writeClipboard(buildFailureReport({ item, parts: parts ?? [], location }));
      setStatus("Report copied");
    } catch (err) {
      setStatus(`Couldn't copy: ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  async function openLogs(): Promise<void> {
    try {
      const err = await bridge?.openLogFolder?.();
      setStatus(err ? `Couldn't open the log folder: ${err}` : "");
    } catch (err) {
      setStatus(`Couldn't open the log folder: ${err instanceof Error ? err.message : String(err)}`);
    }
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal failed-parts-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={`Parts that couldn't be prepared: ${item.title}`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>Couldn’t prepare {item.failed === 1 ? "1 part" : `${item.failed} parts`}</h2>
          <button type="button" className="modal-close" aria-label="Close" onClick={onClose}>
            <IconClose />
          </button>
        </div>
        <div className="failed-parts-body">
          <p className="failed-parts-lead">
            {item.title}: {item.ready.toLocaleString()} of {item.total.toLocaleString()} parts are prepared. The
            rest failed every attempt.
          </p>
          {loadError && (
            <p className="dl-error" role="alert">
              {loadError}
            </p>
          )}
          {!parts && !loadError && <p className="failed-parts-lead">Loading…</p>}
          {parts && parts.length === 0 && <p className="failed-parts-lead">No failed parts are recorded any more.</p>}
          {parts && parts.length > 0 && (
            <ul className="failed-parts-list">
              {parts.map((p) => (
                <li key={p.chunk_id} className="failed-part">
                  <div className="failed-part-head">
                    <span className="failed-part-where">
                      {p.chapter_title ? `${p.chapter_title}, ` : ""}part {p.index + 1}
                    </span>
                    <span className="failed-part-attempts">
                      {p.attempts} {p.attempts === 1 ? "attempt" : "attempts"}
                    </span>
                  </div>
                  <p className="failed-part-text">{p.text}</p>
                  <p className="failed-part-error">{p.error ?? "No error was recorded."}</p>
                </li>
              ))}
            </ul>
          )}
          {!canOpen && location?.dir && <p className="failed-parts-lead">Logs are in {location.dir}</p>}
          <div className="visually-hidden" role="status" aria-live="polite">
            {status}
          </div>
          {status && (
            <p className="failed-parts-status" aria-hidden="true">
              {status}
            </p>
          )}
        </div>
        <div className="failed-parts-actions">
          <button ref={copyRef} type="button" className="dl-ghost" onClick={() => void copy()} disabled={!parts && !loadError}>
            Copy report
          </button>
          {canOpen && (
            <button type="button" className="dl-ghost" onClick={() => void openLogs()}>
              Open log folder
            </button>
          )}
          <button type="button" className="dl-ghost" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
