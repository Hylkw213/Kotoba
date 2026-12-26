/** The word under the mouse lights up in the other language too, on either
 * side (#325). Not the word being read: word order differs, so in Japanese it
 * would jump all over the translation. Drawn with the CSS Custom Highlight
 * API, so nothing is rendered again; silently absent without it. */

import { useEffect, type RefObject } from "react";
import { matchWords, type ChapterWords, type Match, type WordMatches } from "../api/learning";
import { matchesInUnits } from "../lib/codePoints";
import { sentencePlace, tokenAt } from "../lib/learning";
import { letterAt, offsetIn, rangeIn } from "../lib/textPoint";
import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";

const NAMES = ["match-word", "match-word-maybe"] as const;

/** What was found, for as long as the chapter's words are the same: they
 * change with a new dictionary or a corrected word. */
const found = new WeakMap<ChapterWords, WeakMap<Match, WordMatches | null>>();
/** After a failure: not at every move of the mouse. */
const RETRY_MS = 5000;
let busy = false;
/** The newest one asked for meanwhile: a mouse crosses many sentences. */
let next: (() => void) | null = null;

function known(words: ChapterWords, match: Match): WordMatches | null | undefined {
  return found.get(words)?.get(match);
}

/** Has a match's words found out, one request at a time, then calls `done`. */
function find(words: ChapterWords, match: Match, done: () => void): void {
  if (known(words, match) !== undefined) return;
  if (busy) {
    next = () => find(words, match, done);
    return;
  }
  const { text } = useReaderStore.getState();
  const into = useLearningStore.getState().text?.language;
  if (!text || !into) return;
  const keep = (value: WordMatches | null) => {
    if (!found.has(words)) found.set(words, new WeakMap());
    found.get(words)!.set(match, value);
  };
  busy = true;
  const sentences = match[0].map((id) => sentencePlace(text, id)?.text ?? "");
  matchWords({
    sentences,
    language: words.language,
    translation: match[2],
    translation_language: into,
  })
    .then((pairs) => keep(matchesInUnits(pairs, sentences, match[2])), () => {
      keep(null);
      setTimeout(() => found.get(words)?.delete(match), RETRY_MS);
    })
    .finally(() => {
      busy = false;
      done();
      const then = next;
      next = null;
      then?.();
    });
}

interface Lit {
  range: Range;
  sure: boolean;
}

/** Where the word at `start` of a sentence is in the translation on screen. */
function inTranslation(col: Element, words: ChapterWords, match: Match, sentenceId: string, start: number): Lit[] {
  const pairs = known(words, match)?.[match[0].indexOf(sentenceId)] ?? [];
  const shown = col.querySelector(`.reference-sentence[data-match="${match[0][0]}"]`);
  if (!shown) return [];
  return pairs
    .filter((p) => p[0] === start)
    .flatMap(([, from, to, sure]) => {
      const range = rangeIn(shown, from, to);
      return range ? [{ range, sure: sure === 1 }] : [];
    });
}

/** The words of the text that are the translation's word at `offset`. */
function inText(col: Element, words: ChapterWords, match: Match, offset: number): Lit[] {
  const out: Lit[] = [];
  known(words, match)?.forEach((pairs, i) => {
    const id = match[0][i];
    const sentence = col.querySelector(`[data-sentence-id="${id}"]`);
    for (const [start, from, to, sure] of pairs) {
      if (offset < from || offset >= to || !sentence) continue;
      const token = tokenAt(words.sentences[id], start);
      const range = token && rangeIn(sentence, token[0], token[1]);
      if (range) out.push({ range, sure: sure === 1 });
    }
  });
  return out;
}

export function useMatchingWords(column: RefObject<HTMLElement | null>, on: boolean): void {
  useEffect(() => {
    const reg = typeof CSS !== "undefined" ? (CSS as unknown as { highlights?: Map<string, unknown> }).highlights : undefined;
    const HL = (globalThis as unknown as { Highlight?: new (...r: Range[]) => unknown }).Highlight;
    const col = column.current;
    if (!on || !reg || !HL || !col) return;
    let raf = 0;
    let pt: { x: number; y: number } | null = null;
    let gone = false;

    const wordsOf = (sentenceId: string): ChapterWords | null => {
      const { words } = useLearningStore.getState();
      return Object.values(words).find((w) => w && Object.hasOwn(w.sentences, sentenceId)) ?? null;
    };

    const underMouse = (): Lit[] => {
      const place = pt && letterAt(pt.x, pt.y);
      const at = pt && document.elementFromPoint?.(pt.x, pt.y)?.closest<HTMLElement>(".sentence, .reference-sentence");
      if (!place || !at || !col.contains(at)) return [];
      const offset = offsetIn(at, place);
      const own = at.dataset.sentenceId;
      const { matches } = useLearningStore.getState();
      const match = matches.get(own ?? at.dataset.match ?? "");
      const words = match && wordsOf(match[0][0]);
      if (offset === null || !match?.[2] || !words) return [];
      find(words, match, refresh);
      if (!own) {
        const lit = inText(col, words, match, offset);
        const pair = known(words, match)?.flat().find((p) => offset >= p[1] && offset < p[2]);
        const range = pair && rangeIn(at, pair[1], pair[2]);
        return range ? [...lit, { range, sure: pair[3] === 1 }] : lit;
      }
      const token = tokenAt(words.sentences[own], offset);
      return token ? inTranslation(col, words, match, own, token[0]) : [];
    };

    const draw = () => {
      raf = 0;
      if (gone) return;
      const lit = underMouse();
      for (const name of NAMES) {
        const ranges = lit.filter((l) => l.sure === (name === "match-word")).map((l) => l.range);
        if (ranges.length) reg.set(name, new HL(...ranges));
        else reg.delete(name);
      }
    };
    function refresh() {
      if (!raf && !gone) raf = requestAnimationFrame(draw);
    }
    const onMove = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      pt = { x: e.clientX, y: e.clientY };
      refresh();
    };
    const onLeave = () => {
      pt = null;
      refresh();
    };
    col.addEventListener("pointermove", onMove);
    col.addEventListener("pointerleave", onLeave);
    window.addEventListener("scroll", onLeave, true);
    const stopLearning = useLearningStore.subscribe(refresh);
    refresh();
    return () => {
      gone = true;
      if (raf) cancelAnimationFrame(raf);
      col.removeEventListener("pointermove", onMove);
      col.removeEventListener("pointerleave", onLeave);
      window.removeEventListener("scroll", onLeave, true);
      stopLearning();
      for (const name of NAMES) reg.delete(name);
    };
  }, [column, on]);
}
