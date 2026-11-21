import { useEffect, type ReactNode } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import type { Document, GenerationItem, GenerationState, SynthesisProgress } from "../api/types";
import { CoverThumb } from "./CoverThumb";
import { ProgressBar } from "./ProgressBar";

/** How often the panel re-fetches `GET /api/generation` while it's open.
 * The backend only PUBLISHES the `generation.queue` SSE event on queue
 * mutations and auto-dequeue at completion (`App.tsx`'s global subscription
 * keeps `store.generation` current for those, independent of this panel
 * even being mounted) -- it deliberately does NOT publish one per finished
 * chunk (see `apps/api/app/routers/generation.py`), so this poll is the
 * only thing that moves the active item's chunk count/%/ETA between
 * mutations. */
const GENERATION_POLL_INTERVAL_MS = 3000;

function Icon({ children }: { children: ReactNode }) {
  return (
    <svg
      viewBox="0 0 16 16"
      width="16"
      height="16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

function formatCount(n: number): string {
  return n.toLocaleString("en-US");
}

/** "2h 40m" / "45m" / "30s" -- coarser than `ProgressBar`'s own ETA
 * formatting (which never needs hours: an export finishes in minutes, a
 * queued book can take hours), and never shows seconds once we're talking
 * minutes -- nobody needs "40m 12s left" for a number that's an estimate
 * to begin with. Exported for its own test coverage. */
export function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const totalMinutes = Math.round(total / 60);
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  return hours === 0 ? `${minutes}m` : `${hours}h ${minutes}m`;
}

/** Same hash-routing `App.tsx`'s `navigateToDoc` uses -- duplicated rather
 * than imported since `App.tsx` doesn't export it (and importing a
 * component module just for a one-line helper would be an odd dependency
 * direction: this panel is a leaf App.tsx renders, not the reverse). */
function openDoc(docId: string): void {
  window.location.hash = `#/doc/${encodeURIComponent(docId)}`;
}

/** Top-of-panel status line: paused (and why), or the overall "N books · M
 * chunks left · ~ETA" summary, plus a note when a playing document is
 * jumping the queue. */
function GlobalStateLine({
  generation,
  onOpenSettings,
}: {
  generation: GenerationState;
  onOpenSettings: () => void;
}) {
  if (generation.paused) {
    return (
      <div className="generation-status generation-status-paused">
        {generation.gpu_mode === "paused" ? (
          <>
            <span>Generation paused.</span>
            <button type="button" className="library-tab-open-settings" onClick={onOpenSettings}>
              Open Settings
            </button>
          </>
        ) : (
          // vram_pressure: the governor paused synthesis on its own, not the
          // user -- there's nothing to click here, it clears itself once the
          // other app's VRAM use drops (see `GpuStatus.pressure`).
          <span>Generation paused -- another app is using the GPU; it resumes automatically.</span>
        )}
      </div>
    );
  }

  const parts: string[] = [];
  if (generation.items.length > 0) {
    parts.push(`${generation.items.length} book${generation.items.length === 1 ? "" : "s"}`);
    parts.push(
      `${formatCount(generation.remaining_total)} chunk${generation.remaining_total === 1 ? "" : "s"} left`,
    );
    if (generation.eta_s != null) parts.push(`~${formatDuration(generation.eta_s)}`);
  }

  return (
    <div className="generation-status">
      {parts.length > 0 && <div className="generation-status-summary">{parts.join(" · ")}</div>}
      {generation.playing_doc_id != null && (
        <div className="generation-status-playing">
          The book you're listening to is generated first.
        </div>
      )}
    </div>
  );
}

/** The `state === "generating"` item, if there is one -- or, via `note`, the
 * `playing_item` row for a book that's generating purely because it's being
 * listened to (see `GenerationPanel`'s two call sites below and
 * `GenerationState.playing_item`'s docstring in `api/types.ts`). Both are
 * OBSERVED by the backend (`Scheduler.active_doc_ids()`), so this never
 * renders a frozen/fabricated progress bar -- absent entirely rather than a
 * 0%-progress placeholder when there's nothing to show. */
function NowGenerating({ item, note }: { item: GenerationItem; note?: string }) {
  // Only what the backend actually reports: counts always, an ETA only
  // when `eta_s` is present -- never invented.
  const parts = [`${formatCount(item.ready)} of ${formatCount(item.total)} chunks`];
  if (item.eta_s != null) parts.push(`about ${formatDuration(item.eta_s)} left`);
  return (
    <button
      type="button"
      className="generation-now"
      onClick={() => openDoc(item.doc_id)}
      aria-label={`Open ${item.title}`}
    >
      <div className="generation-now-cover">
        {/* `GenerationItem` doesn't carry `has_cover` (it's a slim
            queue-status shape, not the full `Document`) -- `CoverThumb`'s
            own `onError` fallback to the placeholder covers a book with no
            cover just fine, same as it does for a stale `has_cover` flag
            elsewhere. */}
        <CoverThumb docId={item.doc_id} src={api.docCoverUrl(item.doc_id)} hasCover />
      </div>
      <div className="generation-now-info">
        {/* Only present for the `playing_item` call site -- explains
            itself rather than silently looking like a queued book that
            jumped to the front (it isn't queued at all). */}
        {note && <div className="generation-now-note">{note}</div>}
        <div className="generation-now-title">{item.title}</div>
        <ProgressBar fraction={item.fraction} label={parts.join(" · ")} />
      </div>
    </button>
  );
}

/** One row in the "Queue" list -- everything BEHIND the active item.
 * `onOpen` is a separate sibling button from the ↑/↓/Generate next/✕
 * controls (not a wrapping `<button>` around them) since a `<button>`
 * can't legally contain other buttons. */
function QueueRow({
  item,
  canMoveUp,
  canMoveDown,
  onMoveUp,
  onMoveDown,
  onGenerateNext,
  onRemove,
}: {
  item: GenerationItem;
  canMoveUp: boolean;
  canMoveDown: boolean;
  onMoveUp: () => void;
  onMoveDown: () => void;
  onGenerateNext: () => void;
  onRemove: () => void;
}) {
  const pct = Math.round(item.fraction * 100);
  return (
    <li className="generation-queue-item">
      <button
        type="button"
        className="generation-queue-open"
        onClick={() => openDoc(item.doc_id)}
        aria-label={`Open ${item.title}`}
      >
        <span className="generation-queue-position">#{item.position + 1}</span>
        <div className="generation-queue-cover">
          <CoverThumb docId={item.doc_id} src={api.docCoverUrl(item.doc_id)} hasCover />
        </div>
        <div className="generation-queue-info">
          <span className="generation-queue-title">{item.title}</span>
          {/* Reuses the library card's own thin-progress-bar classes per
              B7 rather than inventing a parallel look. */}
          <div className="library-item-progress library-item-progress-synthesis">
            <div className="library-item-progress-track">
              <div className="library-item-progress-fill" style={{ width: `${pct}%` }} />
            </div>
            <span className="library-item-progress-label">
              {formatCount(item.remaining)} chunk{item.remaining === 1 ? "" : "s"} left
            </span>
          </div>
        </div>
      </button>
      <div className="generation-queue-controls">
        <button
          type="button"
          className="generation-queue-btn"
          aria-label={`Move ${item.title} up in the queue`}
          disabled={!canMoveUp}
          title="Move up"
          onClick={onMoveUp}
        >
          <Icon>
            <path d="M8 13V3.5M4 7.2l4-3.9 4 3.9" />
          </Icon>
        </button>
        <button
          type="button"
          className="generation-queue-btn"
          aria-label={`Move ${item.title} down in the queue`}
          disabled={!canMoveDown}
          title="Move down"
          onClick={onMoveDown}
        >
          <Icon>
            <path d="M8 3v9.5M4 8.8l4 3.9 4-3.9" />
          </Icon>
        </button>
        <button
          type="button"
          className="generation-queue-btn generation-queue-btn-next"
          aria-label={`Generate ${item.title} next`}
          title="Generate next"
          onClick={onGenerateNext}
        >
          <Icon>
            <path d="M3 2.5h10M8 14V6M4.6 9l3.4-3.4L11.4 9" />
          </Icon>
        </button>
        <button
          type="button"
          className="generation-queue-btn generation-queue-btn-remove"
          aria-label={`Remove ${item.title} from the queue`}
          title="Remove from queue"
          onClick={onRemove}
        >
          <Icon>
            <path d="M4 4l8 8M12 4l-8 8" />
          </Icon>
        </button>
      </div>
    </li>
  );
}

/** Every ready document with SOME audio already generated for its current
 * engine/voice (`ready + degraded > 0`), independent of the active queue --
 * this is the gap that prompted this section: a book that finished
 * generating (100%, auto-dequeued the moment it hit that) or one that only
 * ever got partially generated from being played (never queued at all)
 * used to show up nowhere in this panel. `synthesisProgress` is fetched by
 * `GenerationPanel`'s own mount effect below, the same way `Library.tsx`'s
 * `readyDocsKey` effect drives its `SynthesisProgressBar` -- this panel
 * doesn't require the user to have visited the Library tab first.
 *
 * Sorted most-complete-first (ties broken alphabetically, for a stable
 * order across polls): this section's whole point is "how done is X", and
 * the case that motivated it -- a book that's actually FINISHED -- is
 * exactly what should surface first, not get buried under a pile of
 * half-generated books. (The alternative, most-recently-active-first,
 * would need a "last synthesized at" timestamp this shape doesn't carry.)
 *
 * A book that's ALSO in the active queue, or is the unqueued
 * `playing_item`, is excluded here rather than duplicated with a badge --
 * it already has its own row above (`NowGenerating`/`QueueRow`), and this
 * section exists only to cover what those two don't. Same principle
 * `playing_item` itself already follows (its own row, never folded into
 * the queue list). One consequence: because every row here is, by
 * construction, NOT currently generating, nothing in this list changes
 * while the panel sits open -- so unlike `Library.tsx`'s card grid this
 * section doesn't need its own 10s poll on top of the mount-time fetch; a
 * book that resumes generating simply moves itself into the queue section
 * on the panel's existing 3s `refreshGeneration` poll instead. */
function GeneratedBooksSection({
  documents,
  synthesisProgress,
  generation,
  enqueueGeneration,
}: {
  documents: Document[];
  synthesisProgress: Record<string, SynthesisProgress>;
  generation: GenerationState;
  /** Same store action `Library.tsx`'s ⋯ menu "Download audiobook" and
   * `Reader.tsx`'s inline generate button already call -- this section's
   * whole second purpose (besides showing progress) is giving a book that
   * was only ever generated incidentally, from being played, a way to
   * actually get queued. */
  enqueueGeneration: (docId: string, position?: number | null) => Promise<void>;
}) {
  const activeIds = new Set(generation.items.map((i) => i.doc_id));
  if (generation.playing_item) activeIds.add(generation.playing_item.doc_id);

  const rows = documents
    .filter((doc) => doc.status === "ready" && !activeIds.has(doc.id))
    .map((doc) => ({ doc, progress: synthesisProgress[doc.id] }))
    .filter(
      (row): row is { doc: Document; progress: SynthesisProgress } =>
        row.progress != null && row.progress.ready + row.progress.degraded > 0,
    )
    .sort((a, b) => {
      if (a.progress.fraction !== b.progress.fraction) return b.progress.fraction - a.progress.fraction;
      return a.doc.title.localeCompare(b.doc.title);
    });

  if (rows.length === 0) return null;

  return (
    <div className="generation-generated-section">
      <h3 className="generation-heading generation-generated-heading">Generated books</h3>
      <ul className="generation-queue-list">
        {rows.map(({ doc, progress }) => {
          const pct = Math.round(progress.fraction * 100);
          const generated = progress.ready + progress.degraded;
          return (
            <li key={doc.id} className="generation-queue-item">
              <button
                type="button"
                className="generation-queue-open"
                onClick={() => openDoc(doc.id)}
                aria-label={`Open ${doc.title}`}
              >
                {/* Same `CoverThumb`/`docCoverUrl`/`has_cover` pattern
                    `Library.tsx`'s grid uses -- unlike `NowGenerating`'s
                    `GenerationItem` (which doesn't carry `has_cover`), this
                    row has the full `Document`, so no `hasCover` fallback
                    needed. */}
                <div className="generation-queue-cover">
                  <CoverThumb src={api.docCoverUrl(doc.id, doc.cover_version)} hasCover={doc.has_cover} />
                </div>
                <div className="generation-queue-info">
                  <span className="generation-queue-title">{doc.title}</span>
                  {/* Same thin-bar classes as `Library.tsx`'s
                      `SynthesisProgressBar` and `QueueRow` above -- unlike
                      that Library bar, this one does NOT hide at 100%: a
                      finished book being prominently visible here is the
                      entire reason this section exists. */}
                  <div className="library-item-progress library-item-progress-synthesis">
                    <div className="library-item-progress-track">
                      <div className="library-item-progress-fill" style={{ width: `${pct}%` }} />
                    </div>
                    <span
                      className="library-item-progress-label"
                      title={`${formatCount(generated)} / ${formatCount(progress.total)} chunks generated`}
                    >
                      {pct}% generated
                    </span>
                  </div>
                </div>
              </button>
              {/* Nothing left to generate once fully covered -- same
                  "hide once 100%" rule `Library.tsx`'s ⋯ menu and
                  the Reader sidebar used to apply. Plain
                  `enqueueGeneration(doc.id)` with no position, same as
                  Library's "Download audiobook" (appends to the end of the
                  queue) -- not the "Generate next"/position-0 variant
                  `QueueRow` above uses, since this book isn't already
                  queued and jumping straight to the front would be a
                  bigger claim on the GPU than a single click here should
                  make. Once enqueued, the next `refreshGeneration` (poll or
                  SSE-triggered, but also the synchronous store update
                  `enqueueGeneration` itself does -- see `store/reader.ts`)
                  adds this doc to `generation.items`, which makes
                  `activeIds` above exclude it here on the very next
                  render -- no separate removal logic needed. */}
              {progress.fraction < 1 && (
                <div className="generation-queue-controls">
                  <button
                    type="button"
                    className="generation-queue-btn generation-generated-generate-btn"
                    aria-label={`Generate ${doc.title}`}
                    onClick={() => void enqueueGeneration(doc.id)}
                  >
                    Generate
                  </button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

/** Sidebar panel rendered from the header's overflow menu (see
 * `App.tsx`'s `sidebarTab === "generation"` branch, wired the same way
 * `Trash` is): the current generation queue end to end -- global GPU/pause
 * state, the book being generated right now with its %, the rest of the
 * queue in order with reorder/remove controls, and chunk counts/ETAs that
 * always agree with the library card and Reader (same `synthesis_summary`
 * numbers underneath, see `api/types.ts`'s `GenerationItem`).
 *
 * `onOpenSettings` mirrors `LibraryTab`'s prop of the same name -- the
 * "explicitly paused" state's only actionable control is "go change
 * `gpu_mode` in Settings". */
export function GenerationPanel({ onOpenSettings }: { onOpenSettings: () => void }) {
  const generation = useReaderStore((s) => s.generation);
  const refreshGeneration = useReaderStore((s) => s.refreshGeneration);
  const enqueueGeneration = useReaderStore((s) => s.enqueueGeneration);
  const dequeueGeneration = useReaderStore((s) => s.dequeueGeneration);
  const reorderGeneration = useReaderStore((s) => s.reorderGeneration);
  const documents = useReaderStore((s) => s.documents);
  const synthesisProgress = useReaderStore((s) => s.synthesisProgress);
  const refreshSynthesisProgress = useReaderStore((s) => s.refreshSynthesisProgress);

  useEffect(() => {
    void refreshGeneration();
    const interval = setInterval(() => void refreshGeneration(), GENERATION_POLL_INTERVAL_MS);
    return () => clearInterval(interval);
  }, [refreshGeneration]);

  // Populates `synthesisProgress` for `GeneratedBooksSection` without
  // depending on the user having visited the Library tab first -- same
  // "fetch for every ready doc" approach as `Library.tsx`'s `readyDocsKey`
  // effect (keyed on ids+statuses, not the `documents` array reference, so
  // an unrelated store update doesn't re-issue a request per doc).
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

  if (!generation) {
    return <p className="library-tab-message">Loading…</p>;
  }

  const activeItem = generation.items.find((i) => i.state === "generating");
  const queuedItems = generation.items.filter((i) => i.state === "queued");

  /** Swaps `docId` with its immediate neighbour (by `delta`, ±1) in the
   * FULL queue order (not just the rendered "queue" rows) and sends the
   * whole reordered id list -- `reorderGeneration`'s contract is a full
   * reorder, not a single-item move (see `services/generation.py::reorder`
   * and `api/client.ts`). Swapping into/out of position 0 is allowed: that
   * position is just "whichever book the scheduler works on first", not a
   * separately-protected slot. */
  function moveBy(docId: string, delta: number): void {
    const ids = generation!.items.map((i) => i.doc_id);
    const idx = ids.indexOf(docId);
    const target = idx + delta;
    if (idx === -1 || target < 0 || target >= ids.length) return;
    [ids[idx], ids[target]] = [ids[target], ids[idx]];
    void reorderGeneration(ids);
  }

  return (
    <div className="generation-panel">
      <GlobalStateLine generation={generation} onOpenSettings={onOpenSettings} />
      {(activeItem || generation.playing_item) && (
        <h3 className="generation-heading">Now making audio</h3>
      )}
      {activeItem && <NowGenerating item={activeItem} />}
      {/* The playing-but-unqueued doc (see `GenerationState.playing_item`'s
          docstring) -- a SEPARATE row, not mixed into the queue list below,
          since it isn't queued at all. Can render alongside `activeItem`
          above: different engines can genuinely be busy at once. */}
      {generation.playing_item && (
        <NowGenerating item={generation.playing_item} note="Generating because you're listening" />
      )}
      {generation.items.length === 0 ? (
        <p className="generation-empty">
          Nothing queued.
          <span className="generation-empty-hint">
            Open a book's ⋯ menu and choose <em>Download audiobook</em> to queue one.
          </span>
        </p>
      ) : (
        queuedItems.length > 0 && (
          <>
          <h3 className="generation-heading">Up next</h3>
          <ul className="generation-queue-list">
            {queuedItems.map((item) => {
              const fullIdx = generation.items.findIndex((i) => i.doc_id === item.doc_id);
              return (
                <QueueRow
                  key={item.doc_id}
                  item={item}
                  canMoveUp={fullIdx > 0}
                  canMoveDown={fullIdx < generation.items.length - 1}
                  onMoveUp={() => moveBy(item.doc_id, -1)}
                  onMoveDown={() => moveBy(item.doc_id, 1)}
                  onGenerateNext={() => void enqueueGeneration(item.doc_id, 0)}
                  onRemove={() => void dequeueGeneration(item.doc_id)}
                />
              );
            })}
          </ul>
          </>
        )
      )}
      {/* Independent of the queue's own empty state above -- this section
          answers "what's been generated so far", not "what's in line",
          and the two questions have different answers (a finished book has
          nothing left to queue). See `GeneratedBooksSection`'s docstring
          for the dedup-with-the-queue and sort-order reasoning. */}
      <GeneratedBooksSection
        documents={documents}
        synthesisProgress={synthesisProgress}
        generation={generation}
        enqueueGeneration={enqueueGeneration}
      />
    </div>
  );
}
