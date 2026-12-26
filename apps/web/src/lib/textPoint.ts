/** From a point on the screen to a place in a sentence, and back to the
 * letters of a word. The readings above words (`<rt>`) are no part of the text. */

interface Place {
  node: Node;
  offset: number;
}

function caretAt(x: number, y: number): Place | null {
  const doc = document as Document & {
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
    caretRangeFromPoint?: (x: number, y: number) => Range | null;
  };
  if (doc.caretPositionFromPoint) {
    const p = doc.caretPositionFromPoint(x, y);
    return p && { node: p.offsetNode, offset: p.offset };
  }
  const r = doc.caretRangeFromPoint?.(x, y);
  return r ? { node: r.startContainer, offset: r.startOffset } : null;
}

/** Before the letter under the point. The caret goes to the nearest gap, so
 * on the right half of a letter it stands behind it: in Chinese or Japanese
 * that would be the next word. Null where the browser can't tell. */
export function letterAt(x: number, y: number): Place | null {
  // A reading can't be selected, so the caret would go to a word nearby.
  const reading = document.elementFromPoint?.(x, y)?.closest("rt")?.firstChild;
  if (reading) return { node: reading, offset: 0 };
  const caret = caretAt(x, y);
  if (!caret || caret.node.nodeType !== Node.TEXT_NODE || caret.offset === 0) return caret;
  const letter = document.createRange();
  letter.setStart(caret.node, caret.offset - 1);
  letter.setEnd(caret.node, caret.offset);
  for (const r of letter.getClientRects?.() ?? []) {
    if (x >= r.left && x < r.right && y >= r.top && y < r.bottom) return { node: caret.node, offset: caret.offset - 1 };
  }
  return caret;
}

/** How many letters of `sentence` stand before a place in it. A place in a
 * reading counts as the start of what it stands above. */
export function offsetIn(sentence: Element, { node, offset }: Place): number | null {
  if (!sentence.contains(node)) return null;
  const range = document.createRange();
  range.selectNodeContents(sentence);
  const ruby = node.parentElement?.closest("rt")?.closest("ruby");
  if (ruby) range.setEndBefore(ruby);
  else range.setEnd(node, offset);
  let extra = 0;
  if (sentence.querySelector("rt")) {
    for (const rt of range.cloneContents().querySelectorAll("rt")) extra += rt.textContent?.length ?? 0;
  }
  return range.toString().length - extra;
}

/** Letters `start` to `end` of a sentence, however many elements they are
 * in, with the reading above them. */
export function rangeIn(sentence: Element, start: number, end: number): Range | null {
  const range = document.createRange();
  const texts = document.createTreeWalker(sentence, NodeFilter.SHOW_TEXT);
  let at = 0;
  let begun = false;
  while (texts.nextNode()) {
    const node = texts.currentNode;
    if (node.parentElement?.closest("rt")) continue;
    const length = node.textContent?.length ?? 0;
    if (!begun && start < at + length) {
      range.setStart(node, start - at);
      begun = true;
    }
    if (begun && end <= at + length) {
      const ruby = end === at + length ? node.parentElement?.closest("ruby") : null;
      if (ruby) range.setEndAfter(ruby);
      else range.setEnd(node, end - at);
      return range;
    }
    at += length;
  }
  return null;
}
