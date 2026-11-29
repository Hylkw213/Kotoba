/** Pure helpers for bookmarks and notes: ordering by position in the book,
 * the Markdown export, and sentence lookups. No store or DOM access, so
 * they're tested on their own (`bookmarks.test.ts`). */

import type { Bookmark, DocumentText } from "../api/types";

/** sentence id -> index in reading order. */
export function sentenceOrder(text: DocumentText): Map<string, number> {
  const order = new Map<string, number>();
  let i = 0;
  for (const block of text.blocks) for (const s of block.sentences) order.set(s.id, i++);
  return order;
}

/** Bookmarks in book order (stable for equal anchors: oldest first). A
 * bookmark whose passage is gone (`lost`) sorts last. */
export function sortByPosition(items: Bookmark[], order: Map<string, number>): Bookmark[] {
  const key = (b: Bookmark) => (b.lost ? Number.MAX_SAFE_INTEGER : (order.get(b.sentence_id) ?? Number.MAX_SAFE_INTEGER));
  return [...items].sort((a, b) => key(a) - key(b) || a.created_at.localeCompare(b.created_at));
}

/** The plain text of one sentence, or "" when the id isn't in `text`. */
export function sentenceText(text: DocumentText, sentenceId: string): string {
  for (const block of text.blocks) {
    for (const s of block.sentences) {
      if (s.id === sentenceId) return block.text.slice(s.char_start - block.char_start, s.char_end - block.char_start);
    }
  }
  return "";
}

/** Ids of every sentence a bookmark covers (its start, a range's end and all
 * between), for the margin markers. Ranges are resolved through `order`. */
export function coveredSentenceIds(b: Bookmark, text: DocumentText, order: Map<string, number>): string[] {
  if (!b.end_sentence_id) return [b.sentence_id];
  const from = order.get(b.sentence_id);
  const to = order.get(b.end_sentence_id);
  if (from === undefined || to === undefined || to < from) return [b.sentence_id];
  const ids: string[] = [];
  for (const block of text.blocks) {
    for (const s of block.sentences) {
      const i = order.get(s.id)!;
      if (i >= from && i <= to) ids.push(s.id);
    }
  }
  return ids;
}

function quoted(text: string): string {
  return text
    .split("\n")
    .map((l) => `> ${l}`.trimEnd())
    .join("\n");
}

/** Markdown for the "Export notes" button: the book title, then per chapter
 * (in book order) each quote as a blockquote with its note beneath. A lost
 * bookmark goes under its chapter's heading when that chapter has found
 * bookmarks, otherwise into a final "Passages not found" section, so a
 * chapter heading never repeats. */
export function bookmarksToMarkdown(title: string, items: Bookmark[], order: Map<string, number>): string {
  const lines: string[] = [`# ${title}`, ""];
  const sorted = sortByPosition(items, order);
  const groups = new Map<string, Bookmark[]>();
  const loose: Bookmark[] = [];
  for (const b of sorted) {
    if (b.lost) continue;
    const key = b.chapter_title ?? "";
    groups.set(key, [...(groups.get(key) ?? []), b]);
  }
  for (const b of sorted) {
    if (!b.lost) continue;
    const g = b.chapter_title ? groups.get(b.chapter_title) : undefined;
    if (g) g.push(b);
    else loose.push(b);
  }
  const emit = (b: Bookmark) => {
    lines.push(quoted(b.quote), "");
    const note = (b.note ?? "").trim();
    if (note) lines.push(note, "");
    if (b.lost) lines.push("_(This passage could not be found after the book was re-extracted.)_", "");
  };
  for (const [ch, group] of groups) {
    if (ch) lines.push(`## ${ch}`, "");
    group.forEach(emit);
  }
  if (loose.length) {
    lines.push("## Passages not found", "");
    loose.forEach(emit);
  }
  return lines.join("\n").replace(/\n{3,}/g, "\n\n").trimEnd() + "\n";
}

/** A safe file name for the exported notes. */
export function notesFileName(title: string): string {
  const base = title.replace(/[\\/:*?"<>|\u0000-\u001f]+/g, " ").replace(/\s+/g, " ").trim() || "Book";
  return `${base.slice(0, 80)} - notes.md`;
}
