import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import * as api from "../api/client";
import type { Document } from "../api/types";
import { useLongPress } from "../lib/longPress";
import { CoverCheck, IconButton, RowButton, SectionTitle, cx } from "../ui";
import { IconChevronLeft, IconChevronRight } from "../ui/icons";
import { CoverThumb } from "./CoverThumb";
import { NowPlayingBadge, type HeaderSelection } from "./Library";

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

/** A titled row of book cards that scrolls sideways, with a chevron at each
 * end that has more (the library's Continue and Read next). */
export function BookRow({
  title,
  label = title,
  count,
  reordering = false,
  children,
}: {
  title: string;
  /** The section's accessible name. */
  label?: string;
  /** How many cards: the chevrons are looked at again when it changes. */
  count: number;
  /** A card is being dragged. */
  reordering?: boolean;
  children: ReactNode;
}) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [arrows, setArrows] = useState({ left: false, right: false });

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
  }, [update, count]);

  function page(dir: -1 | 1) {
    const el = scrollRef.current;
    if (!el) return;
    const card = el.querySelector<HTMLElement>(".continue-row-item")?.offsetWidth ?? 0;
    el.scrollBy({ left: dir * Math.max(card, el.clientWidth - card), behavior: "smooth" });
  }

  return (
    <section className={cx("continue-row", reordering && "continue-row-reordering")} aria-label={label}>
      <SectionTitle as="h2" size="lg">
        {title}
      </SectionTitle>
      <div className="continue-row-viewport">
        {arrows.left && (
          <span className="continue-row-arrow continue-row-arrow-left">
            <IconButton variant="quiet" label="Scroll back" onClick={() => page(-1)}>
              <IconChevronLeft />
            </IconButton>
          </span>
        )}
        {arrows.right && (
          <span className="continue-row-arrow continue-row-arrow-right">
            <IconButton variant="quiet" label="Scroll forward" onClick={() => page(1)}>
              <IconChevronRight />
            </IconButton>
          </span>
        )}
        <div className="continue-row-scroll" ref={scrollRef} onScroll={update}>
          {children}
        </div>
      </div>
    </section>
  );
}

/** One book in a `BookRow`. With `selection` (the grid's own, see `Library`'s
 * `header`) it selects like a grid card: in select mode a click toggles the
 * book and never opens it. */
export function BookRowCard({
  doc,
  active,
  onSelect,
  selection,
  className,
  bar,
  meta,
}: {
  doc: Document;
  active: boolean;
  onSelect: (docId: string) => void;
  selection?: HeaderSelection;
  className?: string;
  /** Between the cover and the title. */
  bar?: ReactNode;
  /** The quiet line under the title. */
  meta: ReactNode;
}) {
  const longPress = useLongPress();
  const selecting = selection?.selecting ?? false;
  const selected = selecting && !!selection?.isSelected(doc.id);
  return (
    <RowButton
      className={cx("library-item", className, active && "active", selecting && "selecting", selected && "selected")}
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
      {bar}
      <div className="library-item-info">
        <div className="library-item-title" dir="auto">{doc.title}</div>
        <div className="library-item-meta">{meta}</div>
      </div>
    </RowButton>
  );
}
