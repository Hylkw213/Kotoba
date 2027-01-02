import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import type { ChapterWords, Match, WordToken } from "../api/learning";
import type { Block, Chunk, DocumentText, Sentence, WordTiming } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { usePlayer } from "../player/PlayerContext";
import { isActivePlaybackState } from "../player/playerRuntime";
import { docImageUrl } from "../api/client";
import { byMachine, gapStarts, hasLevels, isUnspaced, levelStep, parallelRows, pieces, readingParts, statusOf, textDirection, tokenAt, type ParallelRow, type StatusMap } from "../lib/learning";
import { letterAt, offsetIn, rangeIn } from "../lib/textPoint";
import { LineStart } from "./LineStart";
import { useMatchingWords } from "./useMatchingWords";
import { wordRangeAt } from "../lib/wordRange";
import { languageName } from "../lib/language";
import { useLearningStore, type LearningLayout } from "../store/learning";
import { BLOCK_INDEX_ATTR, useBlockWindow } from "./useBlockWindow";
import { useBookmarksStore } from "../store/bookmarks";
import { COLUMN_WIDTH, layoutKey, LINE_HEIGHT, useReadingStore } from "../store/reading";
import { coveredSentenceIds, sentenceOrder } from "../lib/bookmarks";
import { BookmarkGlyph, IconTranslation } from "../ui/icons";
import { useSentenceContextMenu } from "./SentenceContextMenu";
import { useManualScroll } from "./useManualScroll";
import { cx, EmptyState, IconButton, TextButton } from "../ui";

const readerWrap = () => document.querySelector<HTMLElement>(".reader-column-wrap");

/** Where to scroll to: which element, and where in the window it comes. */
type Place = { el: HTMLElement; block: ScrollLogicalPosition };

function placeOf(selector: string, block: ScrollLogicalPosition): Place | null {
  const el = (readerWrap() ?? document).querySelector<HTMLElement>(selector);
  return el && { el, block };
}

/** How near the edge of the window the spoken word may come. */
const WORD_MARGIN_PX = 20;

/** Where the voice is: its sentence. One that is taller than the window can
 * have its middle far from the voice, so there it is the spoken word (or the
 * start, while no word is known yet). */
function spokenPlace(id: string | null): Place | null {
  const sentence = id === null ? null : placeOf(`[data-sentence-id="${id}"]`, "center");
  const wrap = readerWrap();
  if (!sentence || !wrap || sentence.el.getBoundingClientRect().height <= wrap.clientHeight) return sentence;
  const word = sentence.el.querySelector<HTMLElement>(".current-word");
  return word ? { el: word, block: "center" } : { el: sentence.el, block: "start" };
}

/** On the blocks where a click on a word looks it up. */
const LOOK_UP_ATTR = "data-look-up";

/** How long the reading place is held after the text is laid out again. */
const LAYOUT_SETTLE_MS = 300;
/** Something that never settles must not keep the reader from scrolling. */
const LAYOUT_LONGEST_MS = 3000;

/** Renders the WHOLE book as one continuous text, one
 * `<span data-sentence-id>` per sentence, with a thin rule where a chapter
 * starts (the book's own chapter headings are blocks of the text). Scrolling
 * runs from one chapter into the next; `currentChapterId` follows the
 * chapter in the middle of the screen (`setVisibleChapter`), and a request
 * to go to a chapter (`setCurrentChapter`, which bumps `chapterNavNonce`)
 * scrolls there. The ACTIVE sentence (per the audio store) additionally
 * renders one `<span>` per word (so the current word can be highlighted)
 * — every other sentence stays a single span, keeping the DOM small per
 * the plan. Skippable blocks are muted; a block currently skipped by a
 * skip_* toggle is muted more strongly and won't be visited during
 * playback (see `player/Prefetcher.ts`'s `isChunkSkipped`).
 *
 * Rendering is WINDOWED (see `useBlockWindow.ts`): only blocks near the
 * viewport, plus the block owning the active sentence, are mounted; the
 * rest are spacers sized from estimated/measured heights. Limitation:
 * a text selection (or browser find) cannot span unmounted blocks.
 *
 * `docId` is optional — only used for rendering embedded images (passed
 * to `docImageUrl` to build the fetch URL).
 */
export function TextView({
  text,
  chapterId,
  docId,
  startAt = null,
}: {
  text: DocumentText;
  /** The reader's chapter (`currentChapterId`): where the view opens when
   * nothing is being read, and the target of a chapter navigation. */
  chapterId: string;
  docId?: string;
  /** Show this sentence first instead of the one being read. */
  startAt?: string | null;
}) {
  const blocks = text.blocks;
  const chunks = useReaderStore((s) => s.chunks);
  // Subscribe so toggling the global skip_credits setting re-evaluates
  // `player.isBlockSkipped` below without a reload.
  useReaderStore((s) => s.settings?.skip_credits);
  const focusMode = useReaderStore((s) => s.focusMode);
  const recenterNonce = useReaderStore((s) => s.recenterNonce);
  const chapterNavNonce = useReaderStore((s) => s.chapterNavNonce);
  const setVisibleChapter = useReaderStore((s) => s.setVisibleChapter);
  const following = useReaderStore((s) => s.followingPlayback);
  const setFollowingPlayback = useReaderStore((s) => s.setFollowingPlayback);
  const currentSentenceId = useAudioStore((s) => s.currentSentenceId);
  const currentWordIndex = useAudioStore((s) => s.currentWordIndex);
  const currentChunkId = useAudioStore((s) => s.currentChunkId);
  const reading = useReadingStore((s) => s.reading);
  const dir = useReaderStore((s) => textDirection(s.currentDoc?.language ?? null));
  const player = usePlayer();

  // Language learning (#325): the text next to each sentence, and the words.
  const learningPrefs = useLearningStore((s) => s.prefs);
  const language = useLearningStore((s) => s.language);
  const referenceText = useLearningStore((s) => s.text);
  const matches = useLearningStore((s) => s.matches);
  const working = useLearningStore((s) => s.text?.kind === "edition" && (s.reference?.stage === "downloading" || s.reference?.stage === "translating"));
  const revealed = useLearningStore((s) => s.revealed);
  const statuses = useLearningStore((s) => s.statuses);
  const words = useLearningStore((s) => s.words);
  const layout: LearningLayout = referenceText ? learningPrefs.layout : "off";
  const edition = referenceText?.kind === "edition";
  const gaps = useMemo(() => (edition && layout === "beside" ? gapStarts(blocks, matches) : NO_GAPS), [edition, layout, blocks, matches]);
  const learn = useMemo<TextLearning>(
    () => ({
      layout,
      matches,
      gaps,
      revealed,
      working,
      language: referenceText?.language ?? null,
      colours: learningPrefs.colours,
      readings: learningPrefs.readings,
      levels: learningPrefs.levels && hasLevels(language),
      statuses,
    }),
    [layout, matches, gaps, revealed, working, referenceText, language, learningPrefs.colours, learningPrefs.readings, learningPrefs.levels, statuses],
  );
  const began = useLearningStore((s) => s.began);
  const looksUp = language !== null && learningPrefs.lookUp && began;
  const showsWords = language !== null && (learningPrefs.lookUp || learningPrefs.colours || learningPrefs.readings || learn.levels);

  // sentence id -> owning block INDEX, so the render below can hand the
  // highlight props to exactly one block (see the `blocks.map` comment) and
  // the window can force that block to stay mounted.
  const blockIndexForSentence = useMemo(() => {
    const map = new Map<string, number>();
    blocks.forEach((b, i) => {
      for (const sentence of b.sentences) map.set(sentence.id, i);
    });
    return map;
  }, [blocks]);
  // Bookmark margin markers: per block, the sentences a bookmark covers and
  // the ones a marker button hangs on (the first of each bookmark).
  const bookmarkItems = useBookmarksStore((s) => s.items);
  const { bookmarksByBlock, bookmarkBySentence } = useMemo(() => {
    const byBlock = new Map<string, { covered: Set<string>; starts: Map<string, string> }>();
    const bySentence = new Map<string, string>();
    if (bookmarkItems.length === 0) return { bookmarksByBlock: byBlock, bookmarkBySentence: bySentence };
    const order = sentenceOrder(text);
    for (const bm of bookmarkItems) {
      if (bm.lost) continue;
      for (const id of coveredSentenceIds(bm, text, order)) {
        const bi = blockIndexForSentence.get(id);
        if (bi === undefined) continue;
        const blockId = blocks[bi].id;
        let entry = byBlock.get(blockId);
        if (!entry) byBlock.set(blockId, (entry = { covered: new Set(), starts: new Map() }));
        entry.covered.add(id);
        if (id === bm.sentence_id) entry.starts.set(id, bm.id);
        if (!bySentence.has(id)) bySentence.set(id, bm.id);
      }
    }
    return { bookmarksByBlock: byBlock, bookmarkBySentence: bySentence };
  }, [bookmarkItems, text, blocks, blockIndexForSentence]);
  const columnRef = useRef<HTMLDivElement>(null);
  const { onContextMenu, menu: contextMenu } = useSentenceContextMenu(columnRef, bookmarkBySentence);
  const activeBlockIndex = currentSentenceId ? blockIndexForSentence.get(currentSentenceId) : undefined;
  const activeBlockId = activeBlockIndex !== undefined ? blocks[activeBlockIndex].id : undefined;

  // A chapter navigation's target block, kept mounted so it can be
  // scrolled to (see the chapter-navigation effect below).
  const [jump, setJump] = useState<{ index: number; n: number } | null>(null);
  const { intervals, offsets, inViewportWindow, leadFor } = useBlockWindow(
    blocks,
    [activeBlockIndex, startAt ? blockIndexForSentence.get(startAt) : undefined, jump?.index],
    columnRef,
    { key: `${layoutKey(reading)}/${layout}/${learningPrefs.readings}/${learn.levels}`, textScale: reading.size / 100, lineHeight: LINE_HEIGHT[reading.spacing] },
  );
  // The words of the chapters on screen.
  const mountedChapters = showsWords
    ? [...new Set(intervals.flatMap(([from, to]) => blocks.slice(from, to + 1).map((b) => b.chapter_id)))].join(" ")
    : "";
  // Just after another book, the store is still at that one.
  const learningDoc = useLearningStore((s) => s.docId);
  useEffect(() => {
    if (docId && learningDoc !== docId) return;
    for (const id of mountedChapters ? mountedChapters.split(" ") : []) useLearningStore.getState().loadWords(id);
  }, [mountedChapters, language, learningDoc, docId]);
  const activeBlockIndexRef = useRef(activeBlockIndex);
  activeBlockIndexRef.current = activeBlockIndex;
  const inViewportWindowRef = useRef(inViewportWindow);
  inViewportWindowRef.current = inViewportWindow;

  /** Smooth scrolling across a window jump would be cancelled by the
   * scroll-compensation of blocks mounting on the way, so a target that
   * isn't near the viewport is reached instantly. */
  function behaviorFor(preferred: "smooth" | "auto"): "smooth" | "auto" {
    const idx = activeBlockIndexRef.current;
    if (idx !== undefined && !inViewportWindowRef.current(idx)) return "auto";
    return preferred;
  }

  // ---- auto-scroll-to-follow-playback (Spotify synced-lyrics style) ----
  // Keeps the active sentence roughly centered as playback advances.
  // `didInitialScrollRef` remembers the book we've already landed in
  // (`landKey`), so this only fires the (instant, unconditional) "land on my
  // saved position" jump once per book open; every later `currentSentenceId`
  // change during ordinary playback smooth-scrolls instead, and ONLY
  // while `followingRef` is true.
  //
  // A real user scroll (wheel, touch, or a scrolling key -- the signals
  // that can't be confused with our own `scrollIntoView` calls) turns
  // following off, so reading ahead/back isn't fought on every sentence
  // change. There is NO automatic resume: the reader shows a "Back to
  // current" button (`RecenterButton`) and following resumes only when it
  // (or a sentence click, or `player.recenter()`) says so.
  const landKey = `${docId ?? ""}|${blocks[0]?.id ?? ""}`;
  const didInitialScrollRef = useRef<string | null>(null);
  const chapterIdRef = useRef(chapterId);
  chapterIdRef.current = chapterId;
  const followingRef = useRef(following);
  followingRef.current = following;
  const currentSentenceIdRef = useRef(currentSentenceId);
  currentSentenceIdRef.current = currentSentenceId;
  const setFollowing = useCallback(
    (on: boolean) => {
      followingRef.current = on;
      setFollowingPlayback(on);
      if (on) useLearningStore.getState().setPlace(null); // been there
    },
    [setFollowingPlayback],
  );

  useManualScroll(
    readerWrap,
    useCallback(() => setFollowing(false), [setFollowing]),
  );

  // Going somewhere at once: scrolling there one time is not enough. The
  // heights of the blocks around it are measured after that, a font can still
  // be loading, and a translation or readings come in and push the text away.
  // So the place is held until the layout has settled, or until the reader
  // scrolls.
  const holding = useRef<{ release: () => void; longer: () => void } | null>(null);
  const holdPlace = useCallback((find: () => Place | null) => {
    holding.current?.release();
    const container = columnRef.current?.closest<HTMLElement>(".reader-column-wrap") ?? null;
    const last = performance.now() + LAYOUT_LONGEST_MS;
    let until = 0;
    let raf = 0;
    let top: number | undefined;
    const longer = () => {
      until = Math.min(last, performance.now() + LAYOUT_SETTLE_MS);
    };
    const events = ["wheel", "touchmove", "pointerdown", "keydown"] as const;
    const release = () => {
      cancelAnimationFrame(raf);
      for (const type of events) container?.removeEventListener(type, release);
      holding.current = null;
    };
    const hold = () => {
      const place = find();
      const now = place?.el.getBoundingClientRect().top;
      if (place && (top === undefined || Math.abs(now! - top) > 1)) {
        longer();
        place.el.scrollIntoView({ block: place.block, behavior: "auto" });
        top = place.el.getBoundingClientRect().top;
      } else if (!place || document.fonts?.status === "loading") longer();
      if (performance.now() < until) raf = requestAnimationFrame(hold);
      else release();
    };
    longer();
    for (const type of events) container?.addEventListener(type, release, { passive: true });
    holding.current = { release, longer };
    hold();
  }, []);
  const holdCurrent = useCallback(
    () => holdPlace(() => spokenPlace(currentSentenceIdRef.current)),
    [holdPlace],
  );
  /** To the sentence being read: smoothly when it is near. */
  const showCurrent = () => {
    if (behaviorFor("smooth") === "auto") return holdCurrent();
    const place = spokenPlace(currentSentenceIdRef.current);
    place?.el.scrollIntoView({ block: place.block, behavior: "smooth" });
  };
  useEffect(
    () => () => {
      if (!holding.current) return;
      holding.current.release();
      didInitialScrollRef.current = null; // not landed yet (StrictMode runs this twice)
    },
    [],
  );

  // Coming from the Pages view, scrolled away from the voice, or from a saved
  // word: show that sentence here, and don't follow.
  const startAtRef = useRef(startAt);
  useEffect(() => {
    const id = startAtRef.current;
    const el = id ? document.querySelector<HTMLElement>(`[data-sentence-id="${id}"]`) : null;
    if (!el || didInitialScrollRef.current === landKey) return;
    didInitialScrollRef.current = landKey;
    setFollowing(false);
    holdPlace(() => placeOf(`[data-sentence-id="${id}"]`, "start"));
  }, [landKey, setFollowing, holdPlace]);

  // Nothing being read yet: open at the reader's chapter (the saved place's
  // chapter, or where the book's body starts) rather than the first page.
  useEffect(() => {
    if (currentSentenceIdRef.current || startAtRef.current) return;
    const start = blocks.findIndex((b) => b.chapter_id === chapterIdRef.current);
    if (start > 0) setJump((j) => ({ index: start, n: (j?.n ?? 0) + 1 }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [landKey]);

  useEffect(() => {
    if (!currentSentenceId) return;
    const place = spokenPlace(currentSentenceId);
    if (!place) return; // sentence's span not rendered yet -- try again on the next update

    const isInitialLand = didInitialScrollRef.current !== landKey;
    if (isInitialLand) {
      // Fresh book: always land, and don't carry a manual-scroll pause
      // over from whatever book was open before.
      setFollowing(true);
    } else if (!followingRef.current) {
      return; // user is reading elsewhere -- don't fight them
    }

    if (isInitialLand || behaviorFor("smooth") === "auto") holdCurrent();
    else place.el.scrollIntoView({ block: place.block, behavior: "smooth" });
    didInitialScrollRef.current = landKey;
  }, [landKey, currentSentenceId, setFollowing, holdCurrent]);

  // Inside a sentence taller than the window (a table is one sentence too) the
  // voice walks out of view: go along once its word gets to the edge. This also
  // finishes a smooth scroll that blocks mounting on the way cut short.
  useEffect(() => {
    const wrap = readerWrap();
    if (currentWordIndex === null || !followingRef.current || holding.current || !wrap?.clientHeight) return;
    const word = wrap.querySelector(".current-word")?.getBoundingClientRect();
    const view = wrap.getBoundingClientRect();
    if (!word || (word.top >= view.top + WORD_MARGIN_PX && word.bottom <= view.bottom - WORD_MARGIN_PX)) return;
    const place = spokenPlace(currentSentenceId);
    place?.el.scrollIntoView({ block: place.block, behavior: "smooth" });
  }, [currentSentenceId, currentChunkId, currentWordIndex]);

  // ---- going to a chapter (chapter list, chapter nav, a seek elsewhere) ----
  // While following the voice, the voice's sentence is the place to be: it
  // is scrolled to here when it is already in that chapter, and otherwise
  // by the follow effect above once the seek has moved it. Not following,
  // the chapter opens at its first block.
  const lastChapterNavNonceRef = useRef(chapterNavNonce);
  useEffect(() => {
    if (lastChapterNavNonceRef.current === chapterNavNonce) return; // mount, not a request
    lastChapterNavNonceRef.current = chapterNavNonce;
    if (followingRef.current) {
      const idx = activeBlockIndexRef.current;
      if (idx === undefined || blocks[idx]?.chapter_id !== chapterId) return;
      const raf = requestAnimationFrame(showCurrent);
      return () => cancelAnimationFrame(raf);
    }
    const start = blocks.findIndex((b) => b.chapter_id === chapterId);
    if (start >= 0) setJump((j) => ({ index: start, n: (j?.n ?? 0) + 1 }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterNavNonce]);

  // The jump target is mounted by now (it is in the window's forced list).
  useLayoutEffect(() => {
    if (jump) holdPlace(() => placeOf(`[${BLOCK_INDEX_ATTR}="${jump.index}"]`, "start"));
  }, [jump, holdPlace]);

  // ---- the chapter on screen ----
  // The chapter at the middle of the reader is the reader's chapter: the
  // chapter list highlights it, and Pages opens there.
  const hasBlocks = blocks.length > 0;
  useEffect(() => {
    const wrap = readerWrap();
    const column = columnRef.current;
    if (!wrap || !column) return;
    let raf = 0;
    const check = () => {
      raf = 0;
      if (!wrap.clientHeight) return; // hidden (Listen mode)
      const box = wrap.getBoundingClientRect();
      const middle = box.top + box.height / 2;
      let found: number | null = null;
      for (const el of column.querySelectorAll<HTMLElement>(`[${BLOCK_INDEX_ATTR}]`)) {
        if (el.getBoundingClientRect().top > middle) break;
        found = Number(el.getAttribute(BLOCK_INDEX_ATTR));
      }
      const chapter = found !== null ? text.blocks[found]?.chapter_id : undefined;
      if (chapter && chapter !== chapterIdRef.current) setVisibleChapter(chapter);
    };
    const onScroll = () => {
      if (!raf) raf = requestAnimationFrame(check);
    };
    wrap.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      wrap.removeEventListener("scroll", onScroll);
      if (raf) cancelAnimationFrame(raf);
    };
  }, [text, hasBlocks, setVisibleChapter]);

  // Entering/leaving focus mode relays out the reader column (the chapter
  // list and library sidebar appear/disappear, so the text reflows to a
  // different width and the active sentence lands somewhere else on
  // screen). Nothing else re-scrolls until the NEXT sentence change, which
  // at reading speed can be several seconds of looking at the wrong part
  // of the page -- so re-centre on the toggle itself, and resume following
  // even if a manual scroll had paused it.
  const lastFocusModeRef = useRef(focusMode);
  useEffect(() => {
    // Mount (and any re-run that isn't an actual toggle) is already covered
    // by the initial-land effect above -- only react to a real change.
    if (lastFocusModeRef.current === focusMode) return;
    lastFocusModeRef.current = focusMode;
    const id = currentSentenceIdRef.current;
    if (!id) return;
    setFollowing(true);
    // One frame late: the layout change is applied by React in the same
    // commit, but the column's new width/wrapping is only measurable after
    // the browser has laid it out again.
    const raf = requestAnimationFrame(holdCurrent);
    return () => cancelAnimationFrame(raf);
  }, [focusMode, setFollowing, holdCurrent]);

  // Anything else that changes the column's width (the docked voice panel,
  // the window) reflows the text as well: keep the sentence being read in
  // view, unless the user scrolled away from it.
  useEffect(() => {
    const container = document.querySelector<HTMLElement>(".reader-column-wrap");
    if (!container || typeof ResizeObserver === "undefined") return;
    let width = container.clientWidth;
    const ro = new ResizeObserver(() => {
      const now = container.clientWidth;
      if (now === width) return;
      const wasHidden = width === 0;
      width = now;
      const id = currentSentenceIdRef.current;
      if (!now || wasHidden || !id || !followingRef.current) return;
      holdCurrent();
    });
    ro.observe(container);
    return () => ro.disconnect();
  }, [holdCurrent]);

  // New reading settings (font, size, spacing, width) lay the whole text out
  // again. Keep the sentence being read in view; someone reading elsewhere
  // keeps the block at the top of their window. The subscription runs before
  // React renders the change, so that block is found in the old layout.
  useEffect(() => {
    const keepPlace = () => {
      if (holding.current) return holding.current.longer();
      const container = columnRef.current?.closest<HTMLElement>(".reader-column-wrap");
      if (!container) return;
      if (followingRef.current && currentSentenceIdRef.current !== null) return holdCurrent();
      const top = container.getBoundingClientRect().top;
      const topBlock = [...container.querySelectorAll<HTMLElement>(`[${BLOCK_INDEX_ATTR}]`)]
        .find((el) => el.getBoundingClientRect().bottom > top + 1)
        ?.getAttribute(BLOCK_INDEX_ATTR);
      // On the next frame: it is laid out anew by then.
      requestAnimationFrame(() => holdPlace(() => placeOf(`[${BLOCK_INDEX_ATTR}="${topBlock}"]`, "start")));
    };
    const unsubscribeReading = useReadingStore.subscribe((now, before) => {
      if (layoutKey(now.reading) !== layoutKey(before.reading)) keepPlace();
    });
    const unsubscribeLearning = useLearningStore.subscribe((now, before) => {
      const same =
        now.prefs.layout === before.prefs.layout &&
        now.prefs.readings === before.prefs.readings &&
        now.prefs.levels === before.prefs.levels &&
        !now.text === !before.text;
      // The words bring readings; someone scrolling through is left alone.
      if (!same || (now.words !== before.words && (holding.current || followingRef.current))) keepPlace();
    });
    return () => {
      unsubscribeReading();
      unsubscribeLearning();
    };
  }, [holdPlace, holdCurrent]);

  // The word under the mouse, without extra spans: the CSS Custom Highlight
  // API; silently absent elsewhere. Where a click looks the word up it is
  // that word (`look-up-word`), in other books any word (`hover-word`).
  const refreshHoverRef = useRef(() => {});
  useEffect(() => {
    const reg = typeof CSS !== "undefined" ? (CSS as unknown as { highlights?: Map<string, unknown> }).highlights : undefined;
    const HL = (globalThis as unknown as { Highlight?: new (...r: Range[]) => unknown }).Highlight;
    const col = columnRef.current;
    if (!reg || !HL || !col) return;
    let raf = 0;
    let pt: { x: number; y: number } | null = null;
    const show = (name: "hover-word" | "look-up-word" | null, range?: Range | null) => {
      for (const other of ["hover-word", "look-up-word"]) if (other !== name || !range) reg.delete(other);
      if (name && range) reg.set(name, new HL(range));
    };
    const update = () => {
      raf = 0;
      if (!pt) return;
      const sel = window.getSelection?.();
      if (sel && !sel.isCollapsed) return show(null);
      const place = letterAt(pt.x, pt.y);
      const sentence = place?.node.parentElement?.closest<HTMLElement>(".sentence");
      if (!place || !sentence || place.node.nodeType !== Node.TEXT_NODE || !col.contains(sentence)) return show(null);
      const chapter = sentence.closest(`[${LOOK_UP_ATTR}]`)?.getAttribute("data-chapter-id");
      const { language, words } = useLearningStore.getState();
      if (chapter) {
        // Beside the sentence the caret still finds its nearest letter.
        const on = document.elementFromPoint?.(pt.x, pt.y);
        const offset = on && !sentence.contains(on) ? null : offsetIn(sentence, place);
        const token = offset === null ? null : tokenAt(words[chapter]?.sentences[sentence.dataset.sentenceId ?? ""], offset);
        return show("look-up-word", token && rangeIn(sentence, token[0], token[1]));
      }
      const r = isUnspaced(language) ? null : wordRangeAt(place.node.textContent ?? "", place.offset);
      if (!r) return show(null);
      const range = document.createRange();
      range.setStart(place.node, r[0]);
      range.setEnd(place.node, r[1]);
      show("hover-word", range);
    };
    const refresh = () => {
      if (pt && !raf) raf = requestAnimationFrame(update);
    };
    const onMove = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      pt = { x: e.clientX, y: e.clientY };
      refresh();
    };
    const onLeave = () => {
      pt = null;
      show(null);
    };
    refreshHoverRef.current = refresh;
    col.addEventListener("pointermove", onMove);
    col.addEventListener("pointerleave", onLeave);
    window.addEventListener("scroll", onLeave, true);
    return () => {
      refreshHoverRef.current = () => {};
      col.removeEventListener("pointermove", onMove);
      col.removeEventListener("pointerleave", onLeave);
      window.removeEventListener("scroll", onLeave, true);
      if (raf) cancelAnimationFrame(raf);
      show(null);
    };
  }, [hasBlocks]);
  // A sentence that starts to be read, or a word marked as known, is drawn
  // with new elements under a mouse that doesn't move.
  useEffect(() => refreshHoverRef.current(), [currentSentenceId, words, learn]);

  // ---- explicit "take me back to what's being read" (player-bar button) ----
  // Takes the reader back on demand, from wherever in the book they have
  // scrolled to. Following resumes, because
  // pressing the button IS the user saying they're done reading elsewhere.
  const lastRecenterNonceRef = useRef(recenterNonce);
  useEffect(() => {
    if (lastRecenterNonceRef.current === recenterNonce) return; // mount, not a press
    lastRecenterNonceRef.current = recenterNonce;
    const id = currentSentenceIdRef.current;
    if (!id) return;
    setFollowing(true);
    // One frame late, for the same reason the focus-mode effect is: the
    // blocks around the sentence may be committed in this render but not
    // yet laid out.
    const raf = requestAnimationFrame(showCurrent);
    return () => cancelAnimationFrame(raf);
  }, [recenterNonce, setFollowing, holdCurrent]);

  useMatchingWords(columnRef, hasBlocks && language !== null && layout !== "off" && learningPrefs.matchWords);

  // A sentence and its translation light up together under the pointer.
  useEffect(() => {
    const col = columnRef.current;
    if (!col || layout === "off") return;
    let lit: string | null = null;
    const light = (id: string | null) => {
      if (id === lit) return;
      for (const el of col.querySelectorAll(".counterpart")) el.classList.remove("counterpart");
      lit = id;
      if (id) for (const el of col.querySelectorAll(`[data-match="${id}"]`)) el.classList.add("counterpart");
    };
    const onOver = (e: PointerEvent) => {
      const on = e.target as Element;
      // Where words are looked up, the text itself only shows the word.
      const wordOnly = on.closest?.(`[${LOOK_UP_ATTR}] .sentence`);
      light(wordOnly ? null : (on.closest?.("[data-match]")?.getAttribute("data-match") ?? null));
    };
    const onLeave = () => light(null);
    col.addEventListener("pointerover", onOver);
    col.addEventListener("pointerleave", onLeave);
    return () => {
      col.removeEventListener("pointerover", onOver);
      col.removeEventListener("pointerleave", onLeave);
      onLeave();
    };
  }, [layout, hasBlocks]);

  // Clicking a sentence seeks there, so the reader follows from then on. In a
  // book to learn from that is so for the first click; once it is read aloud, a
  // click on a word looks it up, and a double-click reads on from there.
  const reads = useAudioStore((s) => isActivePlaybackState(s.playbackState));
  useEffect(() => {
    if (reads && learningDoc === docId) useLearningStore.getState().begin();
  }, [reads, learningDoc, docId]);
  const seekToSentence = player.seekToSentence;
  const pausePlayer = player.pause;
  const onSentenceClick = useCallback(
    (id: string, e?: { clientX: number; clientY: number; currentTarget: Element; detail?: number }, sentenceCharStart?: number) => {
      const learning = useLearningStore.getState();
      const looksUp = !!learning.language && learning.prefs.lookUp && learning.began;
      const twice = looksUp && e?.detail === 2;
      // The browser selects the word under a double-click.
      if (twice) window.getSelection()?.removeAllRanges();
      // A click that ends a drag-selection is not a seek.
      const sel = typeof window !== "undefined" ? window.getSelection?.() : null;
      if (sel && !sel.isCollapsed) return;
      const off = e && sentenceCharStart !== undefined ? clickedCharOffset(e, sentenceCharStart) : null;
      if (e && off !== null && sentenceCharStart !== undefined && looksUp && !twice) {
        const at = blockIndexForSentence.get(id);
        const block = at === undefined ? undefined : blocks[at];
        const chapterWords = block && learning.words[block.chapter_id];
        const token = tokenAt(chapterWords?.sentences[id], off - sentenceCharStart);
        if (block && chapterWords && token) {
          const from = sentenceCharStart - block.char_start;
          const wasPlaying = isActivePlaybackState(useAudioStore.getState().playbackState) || !!learning.openWord?.wasPlaying;
          pausePlayer();
          learning.setOpenWord({
            wasPlaying,
            sentenceId: id,
            token,
            surface: block.text.slice(from + token[0], from + token[1]),
            lemma: chapterWords.lemmas[token[2]],
            chapterId: block.chapter_id,
            at: { x: e.clientX, y: e.clientY },
          });
          return;
        }
        // Meant to look it up, not to go there: <StartHint> says it can't be.
        if (block && learning.wordsFailed.has(block.chapter_id)) {
          learning.setOpenWord(null);
          learning.retryWords();
          return;
        }
      }
      learning.setOpenWord(null);
      if (learning.language) learning.begin();
      setFollowing(true);
      if (off === null) seekToSentence(id);
      else seekToSentence(id, off);
    },
    [setFollowing, seekToSentence, pausePlayer, blocks, blockIndexForSentence],
  );

  const readFromLine = useCallback(
    (id: string, offset: number) => {
      const at = blockIndexForSentence.get(id);
      const sentence = at === undefined ? undefined : blocks[at].sentences.find((s) => s.id === id);
      if (!sentence) return;
      useLearningStore.getState().setOpenWord(null);
      setFollowing(true);
      seekToSentence(id, sentence.char_start + offset);
    },
    [blocks, blockIndexForSentence, setFollowing, seekToSentence],
  );

  if (blocks.length === 0) {
    return <EmptyState center>This book has no readable text.</EmptyState>;
  }

  // Windowed render: [spacer] blocks [spacer] blocks ... [spacer]. Plain
  // wrapper divs (margins collapse through them as they always did) carry
  // the block index for the hook's measuring.
  const out: ReactNode[] = [];
  let cursor = 0;
  // `lead`: the block after the spacer has its top margin outside its
  // wrapper (nothing to collapse with), already counted in the previous
  // block's extent, so it is taken off the spacer.
  const pushSpacer = (from: number, to: number, key: string, lead = 0) => {
    if (to > from) {
      out.push(<div key={key} aria-hidden style={{ height: Math.max(0, offsets[to] - offsets[from] - lead) }} />);
    }
  };
  for (const [start, end] of intervals) {
    pushSpacer(cursor, start, `gap-${cursor}`, leadFor(start));
    for (let i = start; i <= end; i++) {
      const block = blocks[i];
      // Only the block that OWNS the active sentence gets the highlight
      // props; every other block sees `null`/`null` and so keeps
      // referentially identical props from one word to the next, which
      // is what lets `BlockView`'s `memo` skip it. Without this the
      // whole chapter (600+ sentence spans in a real book) re-rendered
      // on every spoken word.
      const isActiveBlock = activeBlockId === block.id;
      const startsChapter = i > 0 && blocks[i - 1].chapter_id !== block.chapter_id;
      out.push(
        <div
          key={block.id}
          {...{ [BLOCK_INDEX_ATTR]: i, [LOOK_UP_ATTR]: looksUp && words[block.chapter_id] ? "" : undefined }}
          data-chapter-id={block.chapter_id}
        >
          {startsChapter && <hr className="chapter-break" aria-hidden />}
          <BlockView
            block={block}
            dir={dir}
            chunks={chunks}
            currentSentenceId={isActiveBlock ? currentSentenceId : null}
            currentWordIndex={isActiveBlock ? currentWordIndex : null}
            currentChunkId={isActiveBlock ? currentChunkId : null}
            onSentenceClick={onSentenceClick}
            isSkipped={player.isBlockSkipped(block.id)}
            continuesList={block.kind === "reference" && blocks[i - 1]?.kind === "reference"}
            wordsForChunk={player.wordsForChunk}
            docId={docId}
            bookmarks={bookmarksByBlock.get(block.id)}
            learn={learn}
            words={showsWords ? (words[block.chapter_id] ?? undefined) : undefined}
          />
        </div>,
      );
    }
    cursor = end + 1;
  }
  pushSpacer(cursor, blocks.length, `gap-${cursor}`);

  // `overflowAnchor: none`: the hook compensates scrollTop itself when
  // blocks above the viewport are measured; the browser's own anchoring
  // would apply the same correction twice.
  return (
    <div
      className="reader-column"
      ref={columnRef}
      data-font={reading.font}
      data-highlight-sentence={reading.highlightSentence ? undefined : "off"}
      data-highlight-word={reading.highlightWord ? undefined : "off"}
      data-highlight-strength={reading.strength}
      data-word-levels={learn.levels || undefined}
      data-learning-layout={layout === "off" ? undefined : layout}
      lang={language ?? undefined}
      style={
        {
          overflowAnchor: "none",
          "--reader-scale": reading.size / 100,
          "--reader-line-height": LINE_HEIGHT[reading.spacing],
          "--reader-width": COLUMN_WIDTH[reading.width],
        } as CSSProperties
      }
      onContextMenu={onContextMenu}
    >
      {out}
      {looksUp && <LineStart column={columnRef} onStart={readFromLine} />}
      {contextMenu}
    </div>
  );
}

/** Document-global char offset of the click inside the sentence span, via
 * the browser's caret-from-point API; null where unsupported or the caret
 * isn't inside the span. Works whether the sentence is one text node or
 * split into word spans (the Range text length counts across them). */
export function clickedCharOffset(
  e: { clientX: number; clientY: number; currentTarget: Element },
  sentenceCharStart: number,
): number | null {
  const place = letterAt(e.clientX, e.clientY);
  const offset = place && offsetIn(e.currentTarget, place);
  return offset === null ? null : sentenceCharStart + offset;
}

const NO_GAPS: ReadonlySet<string> = new Set();

/** What the reader shows for a learner, the same object for every block. */
export interface TextLearning {
  layout: LearningLayout;
  matches: ReadonlyMap<string, Match>;
  /** The blocks where a passage starts that the other book doesn't have. */
  gaps: ReadonlySet<string>;
  revealed: ReadonlySet<string>;
  /** The passages the other book doesn't have are being translated. */
  working: boolean;
  /** The reference text's language. */
  language: string | null;
  colours: boolean;
  readings: boolean;
  /** A line under each word in the colour of its level, and names coloured. */
  levels: boolean;
  statuses: StatusMap;
}

/** `emphasized`, with the words coloured by how well they are known, their
 * level and their readings above them. `start`/`end` are block offsets inside one
 * sentence, which starts at `sentenceStart`. */
function withWords(
  block: Block,
  start: number,
  end: number,
  sentenceStart: number,
  tokens: WordToken[] | undefined,
  words: ChapterWords | undefined,
  learn: TextLearning | undefined,
): ReactNode {
  if (!learn || !words || !tokens || !(learn.colours || tokens.some((t) => (learn.readings && t[3]) || (learn.levels && t[4])))) {
    return emphasized(block, start, end);
  }
  return pieces(tokens, start - sentenceStart, end - sentenceStart).map(({ start: from, end: to, token }) => {
    const content = emphasized(block, sentenceStart + from, sentenceStart + to);
    if (!token) return <Fragment key={from}>{content}</Fragment>;
    const status = statusOf(words, token, learn.statuses);
    const whole = from === token[0] && to === token[1];
    // A word that is known needs no reading any more.
    const reading = learn.readings && whole && status !== "known" ? token[3] : null;
    const mark = learn.levels ? token[4] : undefined;
    const className =
      cx(
        learn.colours && status !== "known" && `word-${status}`,
        mark && (mark === "name" ? "word-name" : `word-level level-${levelStep(mark)}`),
        // The spoken words can cut one in two: still one line under both.
        mark && from > token[0] && "word-goes-on",
      ) || undefined;
    if (!reading) return className ? <span className={className} key={from}>{content}</span> : <Fragment key={from}>{content}</Fragment>;
    // Only above the kanji, not above the kana that already say it.
    const parts = readingParts(block.text.slice(sentenceStart + from, sentenceStart + to), reading);
    const head = sentenceStart + from + parts.before.length;
    const tail = sentenceStart + to - parts.after.length;
    return (
      <span className={className} key={from}>
        {emphasized(block, sentenceStart + from, head)}
        <ruby>
          {emphasized(block, head, tail)}
          <rt>{parts.reading}</rt>
        </ruby>
        {emphasized(block, tail, sentenceStart + to)}
      </span>
    );
  });
}

/** A match's text in the reference language. */
function ReferenceText({ match, active, learn, onClick }: {
  match: Match;
  active: boolean;
  learn: TextLearning;
  onClick?: () => void;
}) {
  return (
    <span
      className={cx("reference-sentence", active && "current-reference")}
      data-match={match[0][0]}
      title={byMachine(match) ? "Machine translation" : undefined}
      lang={learn.language ?? undefined}
      dir={textDirection(learn.language)}
      onClick={(e) => {
        e.stopPropagation();
        onClick?.();
      }}
    >
      {match[2]}
    </span>
  );
}

/** Why a passage has no text of the other book beside it, and what is done about it. */
function GapNote({ language, translated, working }: { language: string | null; translated: boolean; working: boolean }) {
  const docId = useLearningStore((s) => s.docId);
  const what = `Not in the ${language ? `${languageName(language)} ` : ""}book`;
  return (
    <span className="reference-gap" dir="ltr">
      {translated ? `${what}: machine translation` : working ? `${what}: translating…` : what}
      {!translated && !working && docId && (
        <>
          {" "}
          <TextButton onClick={() => useLearningStore.setState({ dialog: { kind: "edition", docId } })}>Translate it…</TextButton>
        </>
      )}
    </span>
  );
}

interface SentencesProps {
  block: Block;
  chunks: Chunk[];
  currentSentenceId: string | null;
  currentWordIndex: number | null;
  currentChunkId: string | null;
  onSentenceClick: (
    sentenceId: string,
    e?: { clientX: number; clientY: number; currentTarget: Element },
    sentenceCharStart?: number,
  ) => void;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
  /** This block's bookmarked sentences (undefined = none; keeps `BlockView`'s
   * memo intact for blocks without any). */
  bookmarks?: BlockBookmarks;
  learn?: TextLearning;
  /** The words of the block's chapter, once loaded. */
  words?: ChapterWords;
}

/** Bookmark state of one block: sentences a bookmark covers, and the
 * sentence -> bookmark id for those carrying a margin marker. */
export interface BlockBookmarks {
  covered: ReadonlySet<string>;
  starts: ReadonlyMap<string, string>;
}

export interface SentenceSegment {
  text: string;
  /** The word's index into the chunk's `words[]`, or `null` for a plain
   * (non-word, e.g. inter-word whitespace) text run. */
  wordIndex: number | null;
}

/** Splits one sentence's text into word/plain-text segments, given the
 * chunk-relative word timings that overlap it. Pure and framework-free so
 * it can be unit-tested directly (see `TextView.test.ts`) — `TextView`
 * itself just maps the result to `<span>`s.
 *
 * Robust against a malformed/overlapping word span: `s` is clamped to
 * never go backward from `cursor`, so an entry that re-spans already-
 * consumed words can't cause emitted text to be re-sliced and duplicated in
 * the rendered output; it's simply skipped once clamping collapses it to
 * empty. */
export function buildSentenceSegments(
  blockText: string,
  blockCharStart: number,
  sentence: { char_start: number; char_end: number },
  chunkCharStart: number,
  words: WordTiming[],
): SentenceSegment[] {
  const toLocal = (globalOffset: number) => globalOffset - blockCharStart;
  const relevant = words
    .map((w, idx) => ({
      idx,
      globalStart: chunkCharStart + w.char_start,
      globalEnd: chunkCharStart + w.char_end,
    }))
    .filter(({ globalStart, globalEnd }) => globalEnd > sentence.char_start && globalStart < sentence.char_end);

  const segments: SentenceSegment[] = [];
  let cursor = sentence.char_start;

  for (const { idx, globalStart, globalEnd } of relevant) {
    const s = Math.max(globalStart, sentence.char_start, cursor);
    const e = Math.min(globalEnd, sentence.char_end);
    if (s >= e) continue;
    if (s > cursor) segments.push({ text: blockText.slice(toLocal(cursor), toLocal(s)), wordIndex: null });
    segments.push({ text: blockText.slice(toLocal(s), toLocal(e)), wordIndex: idx });
    cursor = e;
  }
  if (cursor < sentence.char_end) {
    segments.push({ text: blockText.slice(toLocal(cursor), toLocal(sentence.char_end)), wordIndex: null });
  }
  return segments;
}

/** One word span's identity: the word index is into the words of ITS OWN
 * chunk, so a sentence spanning several chunks needs the chunk id too. */
export interface ChunkedSegment extends SentenceSegment {
  chunkId: string | null;
}

/** Segments for a whole (possibly multi-chunk) sentence. Each chunk that
 * overlaps the sentence contributes the words of ITS OWN timings, resolved
 * against ITS OWN `char_start`; text no decoded chunk covers stays plain. */
export function buildChunkedSegments(
  blockText: string,
  blockCharStart: number,
  sentence: { char_start: number; char_end: number },
  chunks: Chunk[],
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined,
): ChunkedSegment[] {
  const out: ChunkedSegment[] = [];
  let cursor = sentence.char_start;
  const plainTo = (to: number) => {
    if (to > cursor) {
      out.push({ text: blockText.slice(cursor - blockCharStart, to - blockCharStart), wordIndex: null, chunkId: null });
      cursor = to;
    }
  };
  const overlapping = chunks
    .filter((c) => c.char_end > sentence.char_start && c.char_start < sentence.char_end)
    .sort((x, y) => x.char_start - y.char_start);
  for (const c of overlapping) {
    const rangeStart = Math.max(c.char_start, sentence.char_start, cursor);
    const rangeEnd = Math.min(c.char_end, sentence.char_end);
    if (rangeStart >= rangeEnd) continue;
    plainTo(rangeStart);
    const words = wordsForChunk(c.id);
    if (!words || words.length === 0) {
      plainTo(rangeEnd);
      continue;
    }
    const segs = buildSentenceSegments(
      blockText,
      blockCharStart,
      { char_start: rangeStart, char_end: rangeEnd },
      c.char_start,
      words,
    );
    for (const seg of segs) out.push({ ...seg, chunkId: seg.wordIndex === null ? null : c.id });
    cursor = rangeEnd;
  }
  plainTo(sentence.char_end);
  return out;
}

/** `block.text` from `start` to `end` (block offsets), with its italic and
 * bold parts marked up. Plain text stays one string. */
export function emphasized(block: Block, start: number, end: number): ReactNode {
  const text = block.text;
  const inside = (block.emphasis ?? []).filter((e) => e.start < end && e.end > start);
  if (inside.length === 0) return text.slice(start, end);
  const cuts = new Set([start, end]);
  for (const e of inside) cuts.add(Math.max(start, e.start)).add(Math.min(end, e.end));
  const at = [...cuts].sort((a, b) => a - b);
  return at.slice(0, -1).map((from, i) => {
    const piece = text.slice(from, at[i + 1]);
    const has = (style: "italic" | "bold") => inside.some((e) => e.style === style && e.start <= from && e.end > from);
    const italic = has("italic") ? <em>{piece}</em> : piece;
    return <Fragment key={from}>{has("bold") ? <strong>{italic}</strong> : italic}</Fragment>;
  });
}

function ActiveSentenceContent({
  block,
  sentence,
  chunks,
  currentChunkId,
  currentWordIndex,
  wordsForChunk,
  learn,
  words,
}: {
  learn?: TextLearning;
  words?: ChapterWords;
  block: Block;
  sentence: Sentence;
  chunks: Chunk[];
  currentChunkId: string | null;
  currentWordIndex: number | null;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
}): ReactNode {
  const segments = buildChunkedSegments(block.text, block.char_start, sentence, chunks, wordsForChunk);
  const from = sentence.char_start - block.char_start;
  let end = from;
  const tokens = words?.sentences[sentence.id];
  if (!segments.some((seg) => seg.wordIndex !== null)) {
    return withWords(block, end, sentence.char_end - block.char_start, from, tokens, words, learn);
  }

  return segments.map((seg, i) => {
    const start = end; // segments follow each other without gaps
    end += seg.text.length;
    const content = withWords(block, start, end, from, tokens, words, learn);
    return seg.wordIndex === null ? (
      <Fragment key={`t-${i}`}>{content}</Fragment>
    ) : (
      <span
        className={`word${seg.chunkId === currentChunkId && seg.wordIndex === currentWordIndex ? " current-word" : ""}`}
        key={`w-${i}-${seg.chunkId}-${seg.wordIndex}`}
      >
        {content}
      </span>
    );
  });
}

function BlockSentences({
  block,
  chunks,
  currentSentenceId,
  currentWordIndex,
  currentChunkId,
  onSentenceClick,
  wordsForChunk,
  bookmarks,
  learn,
  words,
  row,
}: SentencesProps & { row?: ParallelRow }): ReactNode {
  const parts: ReactNode[] = [];
  const inline = learn && (learn.layout === "under" || learn.layout === "tap") ? learn : null;
  const to = row?.to ?? block.sentences.length;
  let cursor = row?.from ? block.sentences[row.from].char_start - block.char_start : 0;
  for (let i = row?.from ?? 0; i < to; i++) {
    const sentence = block.sentences[i];
    const match = learn && learn.layout !== "off" ? learn.matches.get(sentence.id) : undefined;
    const start = sentence.char_start - block.char_start;
    const end = sentence.char_end - block.char_start;
    if (start > cursor) {
      parts.push(<Fragment key={`t-${cursor}`}>{emphasized(block, cursor, start)}</Fragment>);
    }
    const isActive = sentence.id === currentSentenceId;
    const markerFor = bookmarks?.starts.get(sentence.id);
    parts.push(
      <span
        className={`sentence${isActive ? " current-sentence" : ""}${bookmarks?.covered.has(sentence.id) ? " bookmarked" : ""}`}
        data-sentence-id={sentence.id}
        data-match={match?.[0][0]}
        key={sentence.id}
        onClick={(e) => onSentenceClick(sentence.id, e, sentence.char_start)}
      >
        {isActive ? (
          <ActiveSentenceContent
            block={block}
            sentence={sentence}
            chunks={chunks}
            currentChunkId={currentChunkId}
            currentWordIndex={currentWordIndex}
            wordsForChunk={wordsForChunk}
            learn={learn}
            words={words}
          />
        ) : (
          withWords(block, start, end, start, words?.sentences[sentence.id], words, learn)
        )}
        {markerFor && (
          <IconButton size="sm"
            className="bookmark-marker"
            label="Bookmark: edit note"
            title="Bookmark: edit note"
            onClick={(e) => {
              e.stopPropagation();
              useBookmarksStore.getState().openEditor({ mode: "edit", id: markerFor });
            }}
          >
            <BookmarkGlyph filled width={14} height={14} />
          </IconButton>
        )}
      </span>,
    );
    cursor = end;
    // The translation stands after the last sentence of its match.
    if (inline && match?.[2] && inline.matches.get(block.sentences[i + 1]?.id) !== match) {
      const first = match[0][0];
      const active = currentSentenceId !== null && match[0].includes(currentSentenceId);
      const open = inline.layout === "under" || inline.revealed.has(first);
      parts.push(
        <Fragment key={`r-${sentence.id}`}>
          {inline.layout === "tap" && (
            <IconButton
              size="xs"
              className="reference-toggle"
              label={open ? "Hide the translation" : "Show the translation"}
              aria-expanded={open}
              onClick={() => useLearningStore.getState().toggleRevealed(first)}
            >
              <IconTranslation />
            </IconButton>
          )}
          {open && (
            <span className="reference-under" dir={textDirection(inline.language)}>
              <ReferenceText match={match} active={active} learn={inline} />
            </span>
          )}
        </Fragment>,
      );
    }
  }
  if (to === block.sentences.length && cursor < block.text.length) {
    parts.push(<Fragment key={`t-${cursor}`}>{emphasized(block, cursor, block.text.length)}</Fragment>);
  }
  return parts;
}

/** `metadata` blocks (author bylines/affiliations/emails/copyright lines
 * on a paper's first page) get a distinct, more prominent label than the
 * raw lowercase `block.kind` other skippable kinds show — "front matter"
 * reads as a real name to a reader where the raw wire value "metadata"
 * doesn't, and it's rendered SHOUTING (like the "(skipped)" state is meant
 * to stand out) specifically for this kind. */
export function skippableLabelText(kind: Block["kind"], isSkipped: boolean): string {
  if (kind === "metadata") {
    return isSkipped ? "FRONT MATTER (SKIPPED)" : "FRONT MATTER";
  }
  const name = kind === "reference" ? "references" : kind;
  return `${name}${isSkipped ? " (skipped)" : ""}`;
}

interface BlockViewProps extends SentencesProps {
  /** The way the book's language is written. */
  dir: "ltr" | "rtl";
  isSkipped: boolean;
  /** Not the first entry of a reference list: the label stands above that one. */
  continuesList: boolean;
  docId?: string;
}

const BlockView = memo(function BlockView({
  block,
  dir,
  chunks,
  currentSentenceId,
  currentWordIndex,
  currentChunkId,
  onSentenceClick,
  isSkipped,
  continuesList,
  wordsForChunk,
  docId,
  bookmarks,
  learn,
  words,
}: BlockViewProps) {
  // Image blocks are rendered as <figure> with the image and optional caption
  if (block.kind === "image") {
    const imageUrl = docId ? docImageUrl(docId, block.image_path) : null;
    const width = block.width || undefined;
    const height = block.height || undefined;
    const aspectRatio = width && height ? `${width} / ${height}` : undefined;
    return (
      <figure className="reader-figure">
        {imageUrl && (
          <img
            src={imageUrl}
            alt={block.alt || "Embedded image"}
            loading="lazy"
            width={width}
            height={height}
            style={aspectRatio ? { aspectRatio } : undefined}
          />
        )}
      </figure>
    );
  }

  const content = (row?: ParallelRow) => (
    <BlockSentences
      row={row}
      block={block}
      chunks={chunks}
      currentSentenceId={currentSentenceId}
      currentWordIndex={currentWordIndex}
      currentChunkId={currentChunkId}
      onSentenceClick={onSentenceClick}
      wordsForChunk={wordsForChunk}
      bookmarks={bookmarks}
      learn={learn}
      words={words}
    />
  );

  /** The block, in rows with the reference text in the second column when
   * that stands beside it. */
  const beside = (own: (content: ReactNode, first: boolean) => ReactNode) => {
    if (learn?.layout !== "beside") return own(content(), true);
    return parallelRows(block, learn.matches).map((row) => (
      <div className={cx("parallel", row.from > 0 && "parallel-next")} key={row.from}>
        <div>{own(content(row), row.from === 0)}</div>
        <div className={cx("parallel-reference", `parallel-${block.kind}`)} dir={textDirection(learn.language)}>
          {row.from === 0 && learn.gaps.has(block.id) && (
            <GapNote language={learn.language} translated={row.matches.some(byMachine)} working={learn.working} />
          )}
          {row.matches.map((m) => (
            <Fragment key={m[0][0]}>
              <ReferenceText
                match={m}
                active={currentSentenceId !== null && m[0].includes(currentSentenceId)}
                learn={learn}
                onClick={() => onSentenceClick(m[0][0])}
              />{" "}
            </Fragment>
          ))}
        </div>
      </div>
    ));
  };

  if (block.kind === "code") return <pre className="code-block">{block.text}</pre>;
  if (block.kind === "title") {
    return beside((text) => <h2 className="block-title" dir={dir}>{text}</h2>);
  }
  if (block.kind === "section-header") {
    return beside((text) => <h3 className="block-section-header" dir={dir}>{text}</h3>);
  }

  const classes = ["reader-block"];
  if (block.skippable) classes.push("skippable");
  if (isSkipped) classes.push("skip-active");
  if (block.kind === "list-item") classes.push("list-item");

  return beside((text, first) => (
    <p className={classes.join(" ")} dir={dir}>
      {first && block.skippable && !continuesList && (
        <span className="skippable-label">{skippableLabelText(block.kind, isSkipped)}</span>
      )}
      {text}
    </p>
  ));
});
