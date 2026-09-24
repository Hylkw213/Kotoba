import { useEffect } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import type { GenerationItem, GenerationState } from "../api/types";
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
  const pct = Math.round(item.fraction * 100);
  const parts = [`${formatCount(item.ready)} / ${formatCount(item.total)} chunks`, `${pct}%`];
  if (item.eta_s != null) parts.push(`~${formatDuration(item.eta_s)} left`);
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
        <CoverThumb src={api.docCoverUrl(item.doc_id)} hasCover />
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
          onClick={onMoveUp}
        >
          ↑
        </button>
        <button
          type="button"
          className="generation-queue-btn"
          aria-label={`Move ${item.title} down in the queue`}
          disabled={!canMoveDown}
          onClick={onMoveDown}
        >
          ↓
        </button>
        <button
          type="button"
          className="generation-queue-btn generation-queue-btn-next"
          aria-label={`Generate ${item.title} next`}
          onClick={onGenerateNext}
        >
          Generate next
        </button>
        <button
          type="button"
          className="generation-queue-btn generation-queue-btn-remove"
          aria-label={`Remove ${item.title} from the queue`}
          onClick={onRemove}
        >
          ✕
        </button>
      </div>
    </li>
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

  useEffect(() => {
    void refreshGeneration();
    const interval = setInterval(() => void refreshGeneration(), GENERATION_POLL_INTERVAL_MS);
    return () => clearInterval(interval);
  }, [refreshGeneration]);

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
          Nothing queued. Open a book's ⋯ menu and choose <em>Generate this book</em>.
        </p>
      ) : (
        queuedItems.length > 0 && (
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
        )
      )}
    </div>
  );
}
