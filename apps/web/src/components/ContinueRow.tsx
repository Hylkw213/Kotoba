import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { formatRelativeDate } from "../lib/relativeDate";
import { CoverThumb } from "./CoverThumb";
import { ReadingProgressBar } from "./Library";

/** Max cards in the "Continue listening" row. */
export const CONTINUE_LIMIT = 12;

/** Library books worth resuming: ready, not finished/trashed, with a
 * started-but-not-done position. Most recently listened first
 * (`last_active_at` desc); books with no `last_active_at` (progress only
 * imported from a KOReader sidecar) come after, by `reading_progress`
 * desc. Capped at `limit`. */
export function selectContinueItems(docs: Document[], limit: number = CONTINUE_LIMIT): Document[] {
  const started = (d: Document) =>
    (d.reading_progress != null && d.reading_progress > 0 && d.reading_progress < 0.99) ||
    (d.reading_progress == null && d.position_sentence_id != null);
  return docs
    .filter(
      (d) =>
        d.library_book_id != null &&
        !d.finished &&
        d.deleted_at == null &&
        d.status === "ready" &&
        started(d),
    )
    .sort((a, b) => {
      if (a.last_active_at && b.last_active_at) {
        return a.last_active_at < b.last_active_at ? 1 : a.last_active_at > b.last_active_at ? -1 : 0;
      }
      if (a.last_active_at) return -1;
      if (b.last_active_at) return 1;
      return (b.reading_progress ?? 0) - (a.reading_progress ?? 0);
    })
    .slice(0, limit);
}

/** Which edge chevrons the row needs: one per side that still has hidden
 * content (1px slack for subpixel scroll positions); none if nothing
 * overflows. */
export function arrowState(
  scrollLeft: number,
  scrollWidth: number,
  clientWidth: number,
): { left: boolean; right: boolean } {
  const max = scrollWidth - clientWidth;
  if (max <= 1) return { left: false, right: false };
  return { left: scrollLeft > 1, right: scrollLeft < max - 1 };
}

function Chevron({ dir }: { dir: "left" | "right" }) {
  return (
    <span className="continue-row-arrow-badge">
      <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <polyline points={dir === "left" ? "15 5 8 12 15 19" : "9 5 16 12 9 19"} />
      </svg>
    </span>
  );
}

/** Netflix-style horizontally scrolling row at the top of the Library tab.
 * Renders nothing when `hidden` (an active search) or there's nothing to
 * resume. Cards reuse the grid's `.library-item` styles. */
export function ContinueRow({
  docs,
  currentDocId,
  onSelect,
  hidden = false,
}: {
  docs: Document[];
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  hidden?: boolean;
}) {
  const items = hidden ? [] : selectContinueItems(docs);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [arrows, setArrows] = useState({ left: false, right: false });
  const itemCount = items.length;

  const update = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const next = arrowState(el.scrollLeft, el.scrollWidth, el.clientWidth);
    setArrows((prev) => (prev.left === next.left && prev.right === next.right ? prev : next));
  }, []);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    update();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, [update, itemCount]);

  function page(dir: -1 | 1) {
    const el = scrollRef.current;
    if (!el) return;
    const card = el.querySelector<HTMLElement>(".continue-row-item")?.offsetWidth ?? 0;
    el.scrollBy({ left: dir * Math.max(card, el.clientWidth - card), behavior: "smooth" });
  }

  if (items.length === 0) return null;
  return (
    <section className="continue-row" aria-label="Continue listening">
      <h3 className="continue-row-heading">Continue listening</h3>
      <div className="continue-row-viewport">
      <div
        className="continue-row-scroll"
        ref={scrollRef}
        onScroll={update}
      >
        {items.map((doc) => (
          <button
            key={doc.id}
            type="button"
            className={`library-item continue-row-item${doc.id === currentDocId ? " active" : ""}`}
            data-doc-id={doc.id}
            onClick={() => onSelect(doc.id)}
          >
            <div className="library-item-cover-wrap">
              <CoverThumb src={api.docCoverUrl(doc.id)} hasCover={doc.has_cover} />
            </div>
            <div className="library-item-info">
              <div className="library-item-title">{doc.title}</div>
              <ReadingProgressBar fraction={doc.reading_progress} finished={false} />
              {doc.last_active_at && (
                <div className="library-item-meta">{formatRelativeDate(doc.last_active_at)}</div>
              )}
            </div>
          </button>
        ))}
      </div>
      {arrows.left && (
        <button type="button" className="continue-row-arrow left" aria-label="Scroll left" onClick={() => page(-1)}>
          <Chevron dir="left" />
        </button>
      )}
      {arrows.right && (
        <button type="button" className="continue-row-arrow right" aria-label="Scroll right" onClick={() => page(1)}>
          <Chevron dir="right" />
        </button>
      )}
      </div>
    </section>
  );
}
