import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { formatRelativeDate } from "../lib/relativeDate";
import { CoverThumb } from "./CoverThumb";
import { NowPlayingBadge, type HeaderSelection } from "./Library";
import { IconChevronLeft, IconChevronRight } from "../ui/icons";
import { useLongPress } from "../lib/longPress";
import { CoverCheck, IconButton, RowButton } from "../ui";

/** Max cards in the "Continue listening" row. */
export const CONTINUE_LIMIT = 12;

/** A book drops out of Continue after this many days without being touched. */
export const CONTINUE_MAX_IDLE_DAYS = 14;

/** Library books worth resuming: ready, not finished/trashed, with a
 * started-but-not-done position, and touched (played / position saved) within
 * the last `CONTINUE_MAX_IDLE_DAYS` days of `now`. Books with no
 * `last_active_at` (progress only imported from a KOReader sidecar) can't
 * prove recency and are excluded. Most recently listened first
 * (`last_active_at` desc). Capped at `limit`. */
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
        d.library_book_id != null &&
        !d.finished &&
        d.deleted_at == null &&
        d.status === "ready" &&
        started(d) &&
        recent(d),
    )
    .sort((a, b) => {
      const ta = Date.parse(a.last_active_at!);
      const tb = Date.parse(b.last_active_at!);
      return tb - ta;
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

/** The thin 3px reading bar under a cover (accent fill on the track). */
function ReadingBar({ fraction }: { fraction: number | null }) {
  const pct = fraction == null ? 0 : Math.max(0, Math.min(100, Math.round(fraction * 100)));
  return (
    <div
      className="continue-bar"
      role="progressbar"
      aria-label="Reading progress"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={pct}
    >
      <div className="continue-bar-fill" style={{ width: `${pct}%` }} />
    </div>
  );
}

/** Horizontally scrolling row of in-progress books at the top of the Library tab.
 * Renders nothing when `hidden` (an active search) or there's nothing to
 * resume. Cards reuse the grid's `.library-item` styles. With `selection`
 * (the grid's own, see `Library`'s `header`) they select like grid cards:
 * in select mode a click toggles the book and never opens it. */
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
  const selecting = selection?.selecting ?? false;
  const items = hidden ? [] : selectContinueItems(docs);
  const longPress = useLongPress();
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
      <h2 className="section-heading continue-row-heading">Continue</h2>
      <div className="continue-row-viewport">
        {arrows.left && (
          <IconButton variant="quiet"
            className="continue-row-arrow continue-row-arrow-left"
            label="Scroll back"
            onClick={() => page(-1)}
          >
            <IconChevronLeft />
          </IconButton>
        )}
        {arrows.right && (
          <IconButton variant="quiet"
            className="continue-row-arrow continue-row-arrow-right"
            label="Scroll forward"
            onClick={() => page(1)}
          >
            <IconChevronRight />
          </IconButton>
        )}
      <div
        className="continue-row-scroll"
        ref={scrollRef}
        onScroll={update}
      >
        {items.map((doc) => {
          const selected = selecting && !!selection?.isSelected(doc.id);
          return (
          <RowButton
            key={doc.id}
            className={`library-item continue-row-item${doc.id === currentDocId ? " active" : ""}${selecting ? " selecting" : ""}${selected ? " selected" : ""}`}
            data-doc-id={doc.id}
            aria-pressed={selecting ? selected : undefined}
            aria-label={selecting ? `Select ${doc.title}` : undefined}
            {...longPress.bind(() => {
              if (!selection) return;
              if (selecting) selection.toggle(doc, false);
              else selection.start(doc);
            })}
            onContextMenu={(e) => {
              if (longPress.fired()) e.preventDefault();
            }}
            onMouseDown={(e) => {
              if (e.shiftKey) e.preventDefault();
            }}
            onClick={(e) => {
              if (longPress.takeFired()) return;
              if (selection && selecting) selection.toggle(doc, e.shiftKey);
              else if (selection && (e.ctrlKey || e.metaKey || e.shiftKey)) selection.start(doc);
              else onSelect(doc.id);
            }}
          >
            <div className="library-item-cover-wrap">
              <CoverThumb src={api.docCoverUrl(doc.id, doc.cover_version)} hasCover={doc.has_cover} title={doc.title} />
              <NowPlayingBadge docId={doc.id} />
              {/* Not a checkbox: the whole card is the button. */}
              {!selecting && selection && (
                // Not a button of its own: the card is one. Its click starts selecting.
                <CoverCheck
                  as="mark"
                  className="library-item-check library-item-check-start"
                  onClick={(e) => {
                    e.stopPropagation();
                    selection.start(doc);
                  }}
                />
              )}
              {selecting && <CoverCheck as="mark" checked={selected} className="library-item-check" />}
            </div>
            <ReadingBar fraction={doc.reading_progress ?? null} />
            <div className="library-item-info">
              <div className="library-item-title">{doc.title}</div>
              <div className="library-item-meta">
                {doc.last_active_at
                  ? formatRelativeDate(doc.last_active_at)
                  : doc.reading_progress != null
                    ? `${Math.round(doc.reading_progress * 100)}% read`
                    : ""}
              </div>
            </div>
          </RowButton>
          );
        })}
      </div>
      </div>
    </section>
  );
}
