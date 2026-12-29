import type { Document } from "../api/types";
import { formatRelativeDate } from "../lib/relativeDate";
import { ProgressBar } from "../ui";
import { BookRow, BookRowCard } from "./BookRow";
import type { HeaderSelection } from "./Library";

/** Max cards in the "Continue listening" row. */
export const CONTINUE_LIMIT = 12;

/** A book drops out of Continue after this many days without being touched. */
export const CONTINUE_MAX_IDLE_DAYS = 14;

/** Books worth resuming: ready, not finished/trashed, with a
 * started-but-not-done position, and touched (played / position saved) within
 * the last `CONTINUE_MAX_IDLE_DAYS` days of `now`. Books with no
 * `last_active_at` (progress only imported from a KOReader sidecar) can't
 * prove recency and are excluded. Most recently listened first
 * (`last_active_at` desc). Capped at `limit`.
 *
 * Also a book that was opened without adding it (`ephemeral`), started or
 * not: it is nowhere else in the library. */
export function selectContinueItems(
  docs: Document[],
  limit: number = CONTINUE_LIMIT,
  now: number = Date.now(),
): Document[] {
  const cutoff = now - CONTINUE_MAX_IDLE_DAYS * 24 * 60 * 60 * 1000;
  const recent = (d: Document) => {
    if (!d.last_active_at) return false;
    const t = Date.parse(d.last_active_at);
    return !Number.isNaN(t) && t >= cutoff;
  };
  const started = (d: Document) =>
    (d.reading_progress != null && d.reading_progress > 0 && d.reading_progress < 0.99) ||
    (d.reading_progress == null && d.position_sentence_id != null);
  return docs
    .filter(
      (d) =>
        d.deleted_at == null &&
        (d.ephemeral || (!d.finished && d.status === "ready" && started(d) && recent(d))),
    )
    .sort((a, b) => {
      const ta = Date.parse(a.last_active_at ?? a.created_at);
      const tb = Date.parse(b.last_active_at ?? b.created_at);
      return tb - ta;
    })
    .slice(0, limit);
}

/** Horizontally scrolling row of in-progress books at the top of the Library tab.
 * Renders nothing when `hidden` (an active search) or there's nothing to
 * resume. Its cards take part in the grid's `selection`. */
export function ContinueRow({
  docs,
  currentDocId,
  onSelect,
  hidden = false,
  selection,
}: {
  docs: Document[];
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  hidden?: boolean;
  selection?: HeaderSelection;
}) {
  const items = hidden ? [] : selectContinueItems(docs);
  if (items.length === 0) return null;
  return (
    <BookRow title="Continue" label="Continue listening" count={items.length}>
      {items.map((doc) => (
        <BookRowCard
          key={doc.id}
          className="continue-row-item"
          doc={doc}
          active={doc.id === currentDocId}
          onSelect={onSelect}
          // What selected books can do is for books in the library.
          selection={doc.ephemeral ? undefined : selection}
          bar={<ProgressBar className="continue-bar" value={(doc.reading_progress ?? 0) * 100} label="Reading progress" />}
          meta={
            doc.ephemeral
              ? "Not in your library"
              : doc.last_active_at
                ? formatRelativeDate(doc.last_active_at)
                : doc.reading_progress != null
                  ? `${Math.round(doc.reading_progress * 100)}% read`
                  : ""
          }
        />
      ))}
    </BookRow>
  );
}
