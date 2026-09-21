import { useEffect } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import type { Document, Engine, SynthesisProgress } from "../api/types";
import { formatRelativeDate } from "../lib/relativeDate";
import { CoverThumb } from "./CoverThumb";

/** Badge text per status. `ready` is the normal state of every book and
 * gets no badge at all -- only the states that need attention (queued /
 * extracting / failed) are shown. */
const STATUS_LABEL: Record<Document["status"], string | null> = {
  uploaded: "queued",
  extracting: "extracting",
  ready: null,
  failed: "failed",
};

/** How often (while at least one document is still <100% generated) the
 * library re-polls `GET /docs/{id}/synthesis` for every open/ready doc.
 * `Reader.tsx` covers the currently-open doc more promptly via a debounced
 * `chunk.ready` SSE refresh; this interval is the fallback for documents
 * that AREN'T open (no SSE subscription for those) and a floor for the
 * open one. */
const SYNTHESIS_POLL_INTERVAL_MS = 10_000;

/** The secondary line under a library item's title — page count, relative
 * upload date, and (once set) the active engine/voice — so documents that
 * share a filename stem (three PDFs all literally named "outline") are
 * distinguishable at a glance instead of only by clicking through. */
function libraryItemMeta(doc: Document, engines: Engine[]): string {
  const parts: string[] = [];
  if (doc.page_count != null) {
    const unit = doc.format === "epub" ? "section" : "page";
    parts.push(doc.page_count === 1 ? `1 ${unit}` : `${doc.page_count} ${unit}s`);
  }
  parts.push(`uploaded ${formatRelativeDate(doc.created_at)}`);
  if (doc.engine_id) {
    const engine = engines.find((e) => e.id === doc.engine_id);
    const voice = engine?.voices.find((v) => v.id === doc.voice_id);
    parts.push(voice ? `${engine?.display_name ?? doc.engine_id} · ${voice.name}` : engine?.display_name ?? doc.engine_id);
  }
  return parts.join(" · ");
}

/** "N% read": the saved reading position as a fraction of the text --
 * `Document.reading_progress`, maintained by the API (and seeded from a
 * KOReader `.sdr` sidecar for library books copied off a Kindle). Hidden
 * while there's nothing to say (never opened / not computable); reads
 * "finished" at 100%. */
function ReadingProgressBar({ fraction }: { fraction: number | null }) {
  if (fraction === null || fraction <= 0) return null;
  const pct = Math.min(100, Math.round(fraction * 100));
  return (
    <div className="library-item-progress library-item-progress-reading" title={`${pct}% read`}>
      <div className="library-item-progress-track">
        <div className="library-item-progress-fill" style={{ width: `${pct}%` }} />
      </div>
      <span className="library-item-progress-label">{pct >= 100 ? "finished" : `${pct}% read`}</span>
    </div>
  );
}

/** Thin under-title progress bar showing how much of the doc's current
 * voice has been synthesized so far -- hidden entirely once there's
 * nothing left to show: no coverage data yet, a doc with zero chunks, or
 * one that's already fully generated (100%). At 0% it reads "not
 * generated" rather than a bar stuck at empty. */
function SynthesisProgressBar({ progress }: { progress: SynthesisProgress | undefined }) {
  if (!progress || progress.total === 0) return null;
  const pct = Math.round(progress.fraction * 100);
  if (pct >= 100) return null;
  const generated = progress.ready + progress.degraded;
  return (
    <div
      className="library-item-progress library-item-progress-synthesis"
      title={`${generated.toLocaleString("en-US")} / ${progress.total.toLocaleString("en-US")} chunks generated`}
    >
      <div className="library-item-progress-track">
        <div className="library-item-progress-fill" style={{ width: `${pct}%` }} />
      </div>
      <span className="library-item-progress-label">{pct === 0 ? "not generated" : `${pct}% generated`}</span>
    </div>
  );
}

export function Library({
  currentDocId,
  onSelect,
  filter,
  emptyMessage = "No documents yet — upload a PDF or EPUB to get started.",
}: {
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  /** Restricts the grid to documents matching this predicate -- e.g. the
   * "Documents" sidebar tab (`App.tsx`) passes `(d) => d.library_book_id
   * == null` and the "Library" tab (`LibraryTab.tsx`) passes the inverse
   * plus its own search filter. Omit to show every document. */
  filter?: (doc: Document) => boolean;
  /** Shown instead of the grid when there's nothing to display, after
   * `filter`. Defaults to the "Documents" tab's own empty-state text. */
  emptyMessage?: string;
}) {
  const allDocuments = useReaderStore((s) => s.documents);
  const documents = filter ? allDocuments.filter(filter) : allDocuments;
  const engines = useReaderStore((s) => s.engines);
  const synthesisProgress = useReaderStore((s) => s.synthesisProgress);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);
  const removeDocument = useReaderStore((s) => s.removeDocument);
  const reextractDocument = useReaderStore((s) => s.reextractDocument);
  const updateDocumentSettingsById = useReaderStore((s) => s.updateDocumentSettingsById);

  // Refresh synthesis coverage whenever the set of ready documents changes
  // (initial load, upload, delete, extraction finishing) -- the "on open"
  // half of the refresh contract. Keyed on ids+statuses rather than the
  // `documents` array reference so an unrelated store update (e.g. a
  // settings PATCH touching one doc) doesn't re-issue a request for every
  // other document too -- one request per doc per meaningful change.
  const readyDocsKey = documents
    .filter((d) => d.status === "ready")
    .map((d) => d.id)
    .join(",");
  useEffect(() => {
    if (!readyDocsKey) return;
    for (const id of readyDocsKey.split(",")) {
      void refreshSynthesisProgress(id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readyDocsKey]);

  // Fallback poll: every 10s, refresh any ready document still <100%
  // generated (covers documents that aren't the currently-open one, which
  // otherwise only gets a `chunk.ready` SSE-triggered refresh via
  // `Reader.tsx`).
  useEffect(() => {
    const interval = setInterval(() => {
      const state = useReaderStore.getState();
      for (const doc of state.documents) {
        if (doc.status !== "ready") continue;
        const fraction = state.synthesisProgress[doc.id]?.fraction ?? 0;
        if (fraction < 1) void state.refreshSynthesisProgress(doc.id);
      }
    }, SYNTHESIS_POLL_INTERVAL_MS);
    return () => clearInterval(interval);
  }, []);

  if (documents.length === 0) {
    return <div className="library-empty">{emptyMessage}</div>;
  }

  return (
    <div className="library">
      {documents.map((doc) => (
        <div
          key={doc.id}
          className={`library-item${doc.id === currentDocId ? " active" : ""}`}
          onClick={() => onSelect(doc.id)}
          title={doc.error ?? undefined}
        >
          <div className="library-item-cover-wrap">
            <CoverThumb src={api.docCoverUrl(doc.id)} hasCover={doc.has_cover} />
            {STATUS_LABEL[doc.status] && (
              <span className={`badge ${doc.status}`}>{STATUS_LABEL[doc.status]}</span>
            )}
            {doc.background_synthesis && doc.status === "ready" && (
              <span className="badge generating">generating</span>
            )}
            <div className="library-item-actions">
              {/* Whole-book background synthesis is opt-in per book: nothing
                  is generated by merely opening a book, only while it plays
                  -- or once this is on. */}
              {doc.status === "ready" && (synthesisProgress[doc.id]?.fraction ?? 0) < 1 && (
                <button
                  className={`library-item-generate${doc.background_synthesis ? " active" : ""}`}
                  aria-label={doc.background_synthesis ? `Stop generating ${doc.title}` : `Generate ${doc.title}`}
                  title={
                    doc.background_synthesis
                      ? "Stop generating audio in the background"
                      : "Generate this book's audio in the background"
                  }
                  onClick={(e) => {
                    e.stopPropagation();
                    void updateDocumentSettingsById(doc.id, {
                      background_synthesis: !doc.background_synthesis,
                    });
                  }}
                >
                  {doc.background_synthesis ? "■" : "▶"}
                </button>
              )}
              <button
                className="library-item-reextract"
                aria-label={`Re-extract ${doc.title}`}
                disabled={doc.status === "extracting"}
                onClick={(e) => {
                  e.stopPropagation();
                  if (
                    confirm(
                      "Re-run text extraction? Chapters and text will be rebuilt; audio for unchanged text is kept.",
                    )
                  ) {
                    void reextractDocument(doc.id);
                  }
                }}
              >
                ↻
              </button>
              {/* Deleting a library-imported doc also tells the API to
                  ignore that file on future rescans (it stays in the
                  read-only library folder) -- the way to get rid of a
                  book that doesn't work, e.g. a DRM-protected EPUB. */}
              <button
                className="library-item-delete"
                aria-label={`Delete ${doc.title}`}
                onClick={(e) => {
                  e.stopPropagation();
                  const note = doc.library_book_id
                    ? " It stays in your library folder but won't be imported again."
                    : " This can't be undone.";
                  if (confirm(`Delete "${doc.title}"?${note}`)) {
                    void removeDocument(doc.id);
                  }
                }}
              >
                ✕
              </button>
            </div>
          </div>
          <div className="library-item-info">
            <div className="library-item-row">
              <span className="library-item-title">{doc.title}</span>
              <span className="library-item-format-badge">{doc.format === "epub" ? "EPUB" : "PDF"}</span>
            </div>
            <span className="library-item-meta">{libraryItemMeta(doc, engines)}</span>
            {doc.status === "ready" && <ReadingProgressBar fraction={doc.reading_progress} />}
            {doc.status === "ready" && <SynthesisProgressBar progress={synthesisProgress[doc.id]} />}
          </div>
        </div>
      ))}
    </div>
  );
}
