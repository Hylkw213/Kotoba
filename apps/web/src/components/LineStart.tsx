/** Where a click on a word looks it up: a button in the margin, beside the line
 * under the mouse, that reads aloud from the start of that line. In a text
 * written from right to left that is the right margin. */

import { useEffect, useState, type RefObject } from "react";
import { letterAt, offsetIn } from "../lib/textPoint";
import { IconButton } from "../ui";
import { IconPlay } from "../ui/icons";

interface Line {
  /** Where the line starts. */
  x: number;
  rtl: boolean;
  y: number;
  sentenceId: string;
  offset: number;
}

const SIZE = 24;
const GAP = 6;

/** The line of text at height `y`, of the paragraph that `target` is in. */
function lineAt(target: Element, y: number): Line | null {
  const paragraph = target.closest("p, h2, h3");
  if (!paragraph) return null;
  const range = document.createRange();
  range.selectNodeContents(paragraph);
  const on = [...(range.getClientRects?.() ?? [])].filter((r) => r.width > 0 && y >= r.top && y < r.bottom);
  if (on.length === 0) return null;
  const rtl = getComputedStyle(paragraph).direction === "rtl";
  const first = on.reduce((a, b) => ((rtl ? b.right > a.right : b.left < a.left) ? b : a));
  const x = rtl ? first.right : first.left;
  const place = letterAt(rtl ? x - 1 : x + 1, y);
  const sentence = place?.node.parentElement?.closest<HTMLElement>(".sentence");
  const offset = place && sentence ? offsetIn(sentence, place) : null;
  if (!sentence?.dataset.sentenceId || offset === null) return null;
  return { x, rtl, y: (first.top + first.bottom) / 2, sentenceId: sentence.dataset.sentenceId, offset };
}

export function LineStart({ column, onStart }: { column: RefObject<HTMLElement | null>; onStart: (sentenceId: string, offset: number) => void }) {
  const [line, setLine] = useState<Line | null>(null);
  useEffect(() => {
    const area = column.current?.closest<HTMLElement>(".reader-column-wrap") ?? column.current;
    if (!area) return;
    let frame = 0;
    let at: PointerEvent | null = null;
    const update = () => {
      frame = 0;
      if (!at || at.buttons) return;
      const { clientX, clientY } = at;
      const target = at.target as Element;
      setLine((was) => {
        const text = target.closest?.(".sentence");
        if (text) return lineAt(text, clientY) ?? was;
        // On the way to it, and up and down the margin: the line beside.
        if (!was || (was.rtl ? clientX < was.x : clientX > was.x)) return was;
        const beside = document.elementFromPoint?.(was.rtl ? was.x - 6 : was.x + 6, clientY)?.closest(".sentence");
        return (beside && lineAt(beside, clientY)) || was;
      });
    };
    const move = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      at = e;
      frame ||= requestAnimationFrame(update);
    };
    const hide = () => {
      at = null;
      setLine(null);
    };
    area.addEventListener("pointermove", move);
    area.addEventListener("pointerleave", hide);
    window.addEventListener("scroll", hide, true);
    return () => {
      if (frame) cancelAnimationFrame(frame);
      area.removeEventListener("pointermove", move);
      area.removeEventListener("pointerleave", hide);
      window.removeEventListener("scroll", hide, true);
    };
  }, [column]);

  if (!line) return null;
  const left = line.rtl ? Math.min(window.innerWidth - SIZE - 2, line.x + GAP) : Math.max(2, line.x - SIZE - GAP);
  return (
    <IconButton
      size="sm"
      className="line-start"
      label="Read from this line"
      title="Read from this line"
      tabIndex={-1}
      style={{ left, top: line.y - SIZE / 2 }}
      onClick={() => {
        setLine(null);
        onStart(line.sentenceId, line.offset);
      }}
    >
      <IconPlay />
    </IconButton>
  );
}
