import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { formatRelativeDate } from "../lib/relativeDate";
import { CoverThumb } from "./CoverThumb";
import { NowPlayingBadge, type HeaderSelection } from "./Library";
import { IconChevronLeft, IconChevronRight } from "../ui/icons";
import { useLongPress } from "../lib/longPress";
import { CoverCheck, IconButton, ProgressBar, RowButton, SectionTitle } from "../ui";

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
  selection: rowSelection,
}: {
  docs: Document[];
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  hidden?: boolean;
  selection?: HeaderSelection;
}) {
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
      <SectionTitle as="h2" size="lg">
        Continue
      </SectionTitle>
      <div className="continue-row-viewport">
        {arrows.left && (
          <span className="continue-row-arrow continue-row-arrow-left">
            <IconButton variant="quiet"
            label="Scroll back"
            onClick={() => page(-1)}
          >
            <IconChevronLeft />
          </IconButton>
          </span>
        )}
        {arrows.right && (
          <span className="continue-row-arrow continue-row-arrow-right">
            <IconButton variant="quiet"
            label="Scroll forward"
            onClick={() => page(1)}
          >
            <IconChevronRight />
          </IconButton>
          </span>
        )}
      <div
        className="continue-row-scroll"
        ref={scrollRef}
        onScroll={update}
      >
        {items.map((doc) => {
          // What selected books can do is for books in the library.
          const selection = doc.ephemeral ? undefined : rowSelection;
          const selecting = selection?.selecting ?? false;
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
            <CoverThumb
              src={api.docCoverUrl(doc.id, doc.cover_version)}
              hasCover={doc.has_cover}
              title={doc.title}
              lift={!selecting}
              selected={selecting && selected}
            >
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
            </CoverThumb>
            <ProgressBar className="continue-bar" value={(doc.reading_progress ?? 0) * 100} label="Reading progress" />
            <div className="library-item-info">
              <div className="library-item-title">{doc.title}</div>
              <div className="library-item-meta">
                {doc.ephemeral
                  ? "Not in your library"
                  : doc.last_active_at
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
