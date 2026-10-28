import { useRef, type KeyboardEvent, type PointerEvent, type RefObject } from "react";
import { clampDividerWidth, type PanelSize } from "../lib/panelResize";

type PanelDividerProps = {
  /** The resizable panel — always the one to the LEFT of the divider. */
  panelRef: RefObject<HTMLElement | null>;
  /** The flex row containing both panels — used to measure how much
   * width is actually available (for the narrow-viewport cap). */
  containerRef: RefObject<HTMLElement | null>;
  size: PanelSize;
  /** Called live on every pointermove (and each keyboard step) with the
   * clamped width, so the panel resizes in real time. */
  onResize: (px: number) => void;
  /** Called on drag end (and each keyboard step) with the final width,
   * so the caller can persist it. */
  onDragEnd: (px: number) => void;
  /** Optional. If a drag is released with the UNCLAMPED width below
   * `collapseBelow` px, `onCollapse` fires instead of `onDragEnd` (so the
   * caller can snap the panel closed and keep its previously stored
   * width). Both must be given for the behaviour to apply. */
  onCollapse?: () => void;
  collapseBelow?: number;
};

/**
 * Thin draggable vertical separator between two adjacent flex panels
 * (used between the app sidebar / main column and between the reader's
 * chapter-nav column / text column). Dragging moves the panel on its
 * left: pointer events with capture (so the drag keeps working once the
 * cursor leaves the 5px strip), plus arrow-key steps for keyboard users
 * (`role="separator"`). All width math lives in `lib/panelResize.ts`;
 * the divider only forwards clamped widths to `onResize`/`onDragEnd`.
 */
export function PanelDivider({ panelRef, containerRef, size, onResize, onDragEnd, onCollapse, collapseBelow }: PanelDividerProps) {
  const drag = useRef<{ pointerId: number; startX: number; startW: number; last: number; raw: number } | null>(null);

  // The RENDERED width, not the requested state: on a narrow window the
  // flex row may have shrunk the panel below its stored width, and
  // starting the drag from the on-screen width is what self-heals that.
  function renderedWidth(): number {
    return panelRef.current?.getBoundingClientRect().width ?? size.initial;
  }

  function containerWidth(): number {
    return containerRef.current?.clientWidth ?? Infinity;
  }

  function onPointerDown(e: PointerEvent<HTMLDivElement>) {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    e.preventDefault();
    // Optional-chain: jsdom doesn't implement pointer capture; every
    // real browser does.
    e.currentTarget.setPointerCapture?.(e.pointerId);
    document.body.classList.add("is-resizing");
    const w = renderedWidth();
    drag.current = { pointerId: e.pointerId, startX: e.clientX, startW: w, last: w, raw: w };
  }

  function onPointerMove(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d || e.pointerId !== d.pointerId) return;
    const next = clampDividerWidth(d.startW, e.clientX - d.startX, size, containerWidth());
    d.last = next;
    d.raw = d.startW + (e.clientX - d.startX);
    onResize(next);
  }

  function endDrag(e: PointerEvent<HTMLDivElement>) {
    const d = drag.current;
    if (!d || e.pointerId !== d.pointerId) return;
    drag.current = null;
    document.body.classList.remove("is-resizing");
    e.currentTarget.releasePointerCapture?.(e.pointerId);
    if (onCollapse && collapseBelow != null && d.raw < collapseBelow) {
      onCollapse();
      return;
    }
    onDragEnd(d.last);
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const base = e.key === "ArrowRight" ? 15 : e.key === "ArrowLeft" ? -15 : 0;
    const step = e.shiftKey ? base * 4 : base;
    if (step === 0) return;
    e.preventDefault();
    const next = clampDividerWidth(renderedWidth(), step, size, containerWidth());
    onResize(next);
    onDragEnd(next);
  }

  return (
    <div
      className="panel-divider"
      role="separator"
      aria-orientation="vertical"
      tabIndex={0}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onKeyDown={onKeyDown}
    >
      <div className="panel-divider-line" aria-hidden="true" />
    </div>
  );
}
