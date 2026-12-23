import { Fragment, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import type { Block, Chunk, DocumentText, Sentence, WordTiming } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { usePlayer } from "../player/PlayerContext";
import { docImageUrl } from "../api/client";
import { wordRangeAt } from "../lib/wordRange";
import { BLOCK_INDEX_ATTR, useBlockWindow } from "./useBlockWindow";
import { useBookmarksStore } from "../store/bookmarks";
import { COLUMN_WIDTH, layoutKey, LINE_HEIGHT, useReadingStore } from "../store/reading";
import { coveredSentenceIds, sentenceOrder } from "../lib/bookmarks";
import { BookmarkGlyph } from "../ui/icons";
import { useSentenceContextMenu } from "./SentenceContextMenu";
import { useManualScroll } from "./useManualScroll";
import { EmptyState, IconButton } from "../ui";

const readerWrap = () => document.querySelector<HTMLElement>(".reader-column-wrap");

/** How long the reading place is held after the text is laid out again. */
const LAYOUT_SETTLE_MS = 300;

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
  const player = usePlayer();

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
    { key: layoutKey(reading), textScale: reading.size / 100, lineHeight: LINE_HEIGHT[reading.spacing] },
  );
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
    },
    [setFollowingPlayback],
  );

  useManualScroll(
    readerWrap,
    useCallback(() => setFollowing(false), [setFollowing]),
  );

  // Coming from the Pages view, scrolled away from the voice: show the same
  // sentence here, and don't follow.
  const startAtRef = useRef(startAt);
  useEffect(() => {
    const id = startAtRef.current;
    const el = id ? document.querySelector<HTMLElement>(`[data-sentence-id="${id}"]`) : null;
    if (!el || didInitialScrollRef.current === landKey) return;
    didInitialScrollRef.current = landKey;
    setFollowing(false);
    el.scrollIntoView({ block: "start", behavior: "auto" });
  }, [landKey, setFollowing]);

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
    const el = document.querySelector<HTMLElement>(`[data-sentence-id="${currentSentenceId}"]`);
    if (!el) return; // sentence's span not rendered yet -- try again on the next update

    const isInitialLand = didInitialScrollRef.current !== landKey;
    if (isInitialLand) {
      // Fresh book: always land, and don't carry a manual-scroll pause
      // over from whatever book was open before.
      setFollowing(true);
    } else if (!followingRef.current) {
      return; // user is reading elsewhere -- don't fight them
    }

    el.scrollIntoView({ block: "center", behavior: isInitialLand ? "auto" : behaviorFor("smooth") });
    didInitialScrollRef.current = landKey;
  }, [landKey, currentSentenceId, setFollowing]);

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
      const id = currentSentenceIdRef.current;
      const raf = requestAnimationFrame(() => {
        document
          .querySelector<HTMLElement>(`[data-sentence-id="${id}"]`)
          ?.scrollIntoView({ block: "center", behavior: behaviorFor("smooth") });
      });
      return () => cancelAnimationFrame(raf);
    }
    const start = blocks.findIndex((b) => b.chapter_id === chapterId);
    if (start >= 0) setJump((j) => ({ index: start, n: (j?.n ?? 0) + 1 }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chapterNavNonce]);

  // The jump target is mounted by now (it is in the window's forced list).
  // Measuring the blocks around it can still move it, so it is placed again
  // on the next frame.
  useLayoutEffect(() => {
    if (!jump) return;
    const place = () =>
      columnRef.current
        ?.querySelector<HTMLElement>(`[${BLOCK_INDEX_ATTR}="${jump.index}"]`)
        ?.scrollIntoView({ block: "start", behavior: "auto" });
    place();
    const raf = requestAnimationFrame(place);
    return () => cancelAnimationFrame(raf);
  }, [jump]);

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
    const raf = requestAnimationFrame(() => {
      document
        .querySelector<HTMLElement>(`[data-sentence-id="${id}"]`)
        ?.scrollIntoView({ block: "center", behavior: "auto" });
    });
    return () => cancelAnimationFrame(raf);
  }, [focusMode, setFollowing]);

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
      document
        .querySelector<HTMLElement>(`[data-sentence-id="${id}"]`)
        ?.scrollIntoView({ block: "center", behavior: "auto" });
    });
    ro.observe(container);
    return () => ro.disconnect();
  }, []);

  // New reading settings (font, size, spacing, width) lay the whole text out
  // again. Keep the sentence being read in view; someone reading elsewhere
  // keeps the block at the top of their window. The subscription runs before
  // React renders the change, so that block is found in the old layout.
  // Once is not enough: block heights are measured again after the first
  // scroll and a font can still be loading, so the place is held until the
  // layout has settled, or until the reader scrolls.
  useEffect(() => {
    let raf = 0;
    let removeListeners = () => {};
    const release = () => {
      cancelAnimationFrame(raf);
      removeListeners();
    };
    const unsubscribe = useReadingStore.subscribe((now, before) => {
      if (layoutKey(now.reading) === layoutKey(before.reading)) return;
      const container = columnRef.current?.closest<HTMLElement>(".reader-column-wrap");
      if (!container) return;
      release();
      const top = container.getBoundingClientRect().top;
      const following = followingRef.current && currentSentenceIdRef.current !== null;
      const topBlock = [...container.querySelectorAll<HTMLElement>(`[${BLOCK_INDEX_ATTR}]`)]
        .find((el) => el.getBoundingClientRect().bottom > top + 1)
        ?.getAttribute(BLOCK_INDEX_ATTR);
      let until = performance.now() + LAYOUT_SETTLE_MS;
      const hold = () => {
        const selector = following
          ? `[data-sentence-id="${currentSentenceIdRef.current}"]`
          : `[${BLOCK_INDEX_ATTR}="${topBlock}"]`;
        container
          .querySelector<HTMLElement>(selector)
          ?.scrollIntoView({ block: following ? "center" : "start", behavior: "auto" });
        if (document.fonts?.status === "loading") until = performance.now() + LAYOUT_SETTLE_MS;
        if (performance.now() < until) raf = requestAnimationFrame(hold);
        else removeListeners();
      };
      const events = ["wheel", "touchmove", "pointerdown", "keydown"] as const;
      for (const type of events) container.addEventListener(type, release, { passive: true });
      removeListeners = () => {
        for (const type of events) container.removeEventListener(type, release);
      };
      raf = requestAnimationFrame(hold);
    });
    return () => {
      unsubscribe();
      release();
    };
  }, []);

  // Hover underline on any word, without extra spans: the CSS Custom
  // Highlight API (`::highlight(hover-word)`); silently absent elsewhere.
  useEffect(() => {
    const reg = typeof CSS !== "undefined" ? (CSS as unknown as { highlights?: Map<string, unknown> }).highlights : undefined;
    const HL = (globalThis as unknown as { Highlight?: new (...r: Range[]) => unknown }).Highlight;
    const col = columnRef.current;
    if (!reg || !HL || !col) return;
    let raf = 0;
    let pt: { x: number; y: number } | null = null;
    const clear = () => void reg.delete("hover-word");
    const update = () => {
      raf = 0;
      if (!pt) return;
      const sel = window.getSelection?.();
      if (sel && !sel.isCollapsed) return clear();
      const doc = document as Document & {
        caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
        caretRangeFromPoint?: (x: number, y: number) => Range | null;
      };
      let node: Node | null = null;
      let off = 0;
      if (doc.caretPositionFromPoint) {
        const p = doc.caretPositionFromPoint(pt.x, pt.y);
        if (p) ({ offsetNode: node, offset: off } = p);
      } else if (doc.caretRangeFromPoint) {
        const r = doc.caretRangeFromPoint(pt.x, pt.y);
        if (r) ({ startContainer: node, startOffset: off } = r);
      }
      if (!node || node.nodeType !== Node.TEXT_NODE || !col.contains(node) || !node.parentElement?.closest(".sentence")) {
        return clear();
      }
      const r = wordRangeAt(node.textContent ?? "", off);
      if (!r) return clear();
      const range = document.createRange();
      range.setStart(node, r[0]);
      range.setEnd(node, r[1]);
      reg.set("hover-word", new HL(range));
    };
    const onMove = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      pt = { x: e.clientX, y: e.clientY };
      if (!raf) raf = requestAnimationFrame(update);
    };
    const onLeave = () => {
      pt = null;
      clear();
    };
    col.addEventListener("pointermove", onMove);
    col.addEventListener("pointerleave", onLeave);
    window.addEventListener("scroll", onLeave, true);
    return () => {
      col.removeEventListener("pointermove", onMove);
      col.removeEventListener("pointerleave", onLeave);
      window.removeEventListener("scroll", onLeave, true);
      if (raf) cancelAnimationFrame(raf);
      clear();
    };
  }, [hasBlocks]);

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
    const raf = requestAnimationFrame(() => {
      document
        .querySelector<HTMLElement>(`[data-sentence-id="${id}"]`)
        ?.scrollIntoView({ block: "center", behavior: behaviorFor("smooth") });
    });
    return () => cancelAnimationFrame(raf);
  }, [recenterNonce, setFollowing]);

  // Clicking a sentence seeks there, so the reader follows from then on.
  const seekToSentence = player.seekToSentence;
  const onSentenceClick = useCallback(
    (id: string, e?: { clientX: number; clientY: number; currentTarget: Element }, sentenceCharStart?: number) => {
      // A click that ends a drag-selection is not a seek.
      const sel = typeof window !== "undefined" ? window.getSelection?.() : null;
      if (sel && !sel.isCollapsed) return;
      setFollowing(true);
      const off = e && sentenceCharStart !== undefined ? clickedCharOffset(e, sentenceCharStart) : null;
      if (off === null) seekToSentence(id);
      else seekToSentence(id, off);
    },
    [setFollowing, seekToSentence],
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
        <div key={block.id} {...{ [BLOCK_INDEX_ATTR]: i }} data-chapter-id={block.chapter_id}>
          {startsChapter && <hr className="chapter-break" aria-hidden />}
          <BlockView
            block={block}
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
  const doc = document as Document & {
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
    caretRangeFromPoint?: (x: number, y: number) => Range | null;
  };
  let node: Node | null = null;
  let offset = 0;
  if (doc.caretPositionFromPoint) {
    const p = doc.caretPositionFromPoint(e.clientX, e.clientY);
    if (p) ({ offsetNode: node, offset } = p);
  } else if (doc.caretRangeFromPoint) {
    const r = doc.caretRangeFromPoint(e.clientX, e.clientY);
    if (r) ({ startContainer: node, startOffset: offset } = r);
  }
  const el = e.currentTarget;
  if (!node || !el.contains(node)) return null;
  const range = document.createRange();
  range.selectNodeContents(el);
  range.setEnd(node, offset);
  return sentenceCharStart + range.toString().length;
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
}: {
  block: Block;
  sentence: Sentence;
  chunks: Chunk[];
  currentChunkId: string | null;
  currentWordIndex: number | null;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
}): ReactNode {
  const segments = buildChunkedSegments(block.text, block.char_start, sentence, chunks, wordsForChunk);
  let end = sentence.char_start - block.char_start;
  if (!segments.some((seg) => seg.wordIndex !== null)) {
    return emphasized(block, end, sentence.char_end - block.char_start);
  }

  return segments.map((seg, i) => {
    const start = end; // segments follow each other without gaps
    end += seg.text.length;
    const content = emphasized(block, start, end);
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
}: SentencesProps): ReactNode {
  const parts: ReactNode[] = [];
  let cursor = 0;
  for (const sentence of block.sentences) {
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
          />
        ) : (
          emphasized(block, start, end)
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
  }
  if (cursor < block.text.length) {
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
  isSkipped: boolean;
  /** Not the first entry of a reference list: the label stands above that one. */
  continuesList: boolean;
  docId?: string;
}

const BlockView = memo(function BlockView({
  block,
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

  const content = (
    <BlockSentences
      block={block}
      chunks={chunks}
      currentSentenceId={currentSentenceId}
      currentWordIndex={currentWordIndex}
      currentChunkId={currentChunkId}
      onSentenceClick={onSentenceClick}
      wordsForChunk={wordsForChunk}
      bookmarks={bookmarks}
    />
  );

  if (block.kind === "code") return <pre className="code-block">{block.text}</pre>;
  if (block.kind === "title") {
    return <h2 className="block-title">{content}</h2>;
  }
  if (block.kind === "section-header") {
    return <h3 className="block-section-header">{content}</h3>;
  }

  const classes = ["reader-block"];
  if (block.skippable) classes.push("skippable");
  if (isSkipped) classes.push("skip-active");
  if (block.kind === "list-item") classes.push("list-item");

  return (
    <p className={classes.join(" ")}>
      {block.skippable && !continuesList && (
        <span className="skippable-label">{skippableLabelText(block.kind, isSkipped)}</span>
      )}
      {content}
    </p>
  );
});
