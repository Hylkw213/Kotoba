import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type MutableRefObject,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { getDocumentPositions } from "../api/client";
import type { DocumentText, SentencePositions } from "../api/types";
import { coveredSentenceIds, sentenceOrder } from "../lib/bookmarks";
import {
  clampZoom,
  layoutPages,
  MAX_ZOOM,
  MIN_ZOOM,
  nextZoom,
  PAGE_PADDING,
  pagesNear,
  placeOfSentence,
  rectsByPage,
  sentenceAtSpot,
  spotAt,
  yOfSpot,
  type PageBox,
  type PageLayout,
  type SentenceRect,
  type Spot,
} from "../lib/pageLayout";
import { loadPagesZoom, storePagesZoom } from "../lib/pageViewPrefs";
import { openPdf, type OpenPdf, type PDFDocumentProxy, type PDFPageProxy, type RenderTask } from "../lib/pdf";
import { usePlayer } from "../player/PlayerContext";
import { useAudioStore } from "../store/audio";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { useReadingStore } from "../store/reading";
import { useSentenceContextMenu } from "./SentenceContextMenu";
import { elementOf, useManualScroll } from "./useManualScroll";
import { Button, IconButton } from "../ui";

const NO_POSITIONS: SentencePositions = { version: 1, pages: [], sentences: {} };
const NO_RECTS: SentenceRect[] = [];
const NO_IDS: ReadonlySet<string> = new Set();

/** A canvas bigger than this is drawn smaller and scaled up: zoomed in far on
 * a high-resolution screen, a page would take hundreds of MB. */
const MAX_CANVAS_PIXELS = 12_000_000;
/** Pages that only fly past while scrolling aren't drawn. */
const DRAW_DELAY_MS = 60;

/** The pages of a PDF as they were printed, in one long scroll, with the
 * spoken sentence highlighted. Counterpart of `TextView`, following the same
 * player state; unlike it, it shows the whole book and not one chapter.
 * `currentChapterId` follows what is on screen.
 *
 * Only pages near the viewport exist in the DOM. Their sentences are
 * transparent boxes with the same `data-sentence-id` as `TextView`'s spans,
 * which is how clicks, the bookmark menu and `RecenterButton` find them. */
export function PageView({
  text,
  docId,
  hidden,
  startAt,
  spotRef,
}: {
  text: DocumentText;
  docId: string;
  hidden: boolean;
  /** Show this sentence first instead of the one being read. */
  startAt: string | null;
  /** Filled with a function that tells which sentence is at the top. */
  spotRef: MutableRefObject<(() => string | null) | null>;
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const player = usePlayer();
  const currentSentenceId = useAudioStore((s) => s.currentSentenceId);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const recenterNonce = useReaderStore((s) => s.recenterNonce);
  const focusMode = useReaderStore((s) => s.focusMode);
  const setFollowing = useReaderStore((s) => s.setFollowingPlayback);

  // ---- the file and the positions ----
  const [open, setOpen] = useState<OpenPdf | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const ctrl = new AbortController();
    let opened: OpenPdf | null = null;
    setOpen(null);
    setError(null);
    const failed = (err: unknown) => {
      if (ctrl.signal.aborted) return;
      console.error("[pages]", err);
      setError("The pages of this PDF can't be shown.");
    };
    openPdf(docId, ctrl.signal, failed).then((o) => {
      if (ctrl.signal.aborted) return o.close();
      opened = o;
      setOpen(o);
    }, failed);
    return () => {
      ctrl.abort();
      opened?.close();
    };
  }, [docId, attempt]);

  const highlightSentence = useReadingStore((s) => s.reading.highlightSentence);
  const strength = useReadingStore((s) => s.reading.strength);

  // `text` too: a new extraction has new sentence ids.
  const [positions, setPositions] = useState<SentencePositions | null>(null);
  useEffect(() => {
    let stale = false;
    getDocumentPositions(docId).then(
      (p) => !stale && setPositions(p),
      () => !stale && setPositions(NO_POSITIONS),
    );
    return () => {
      stale = true;
    };
  }, [docId, text]);
  const byPage = useMemo(() => rectsByPage(positions ?? NO_POSITIONS), [positions]);

  // Page sizes: from the positions, else every page is taken to be like the
  // first until it has been loaded.
  const [measured, setMeasured] = useState<ReadonlyMap<number, readonly [number, number]>>(new Map());
  useEffect(() => {
    if (!open || !positions || positions.pages.length > 0) return;
    let stale = false;
    open.pdf.getPage(1).then(
      (page) => {
        const v = page.getViewport({ scale: 1 });
        if (!stale) setMeasured((m) => new Map(m).set(0, [v.width, v.height]));
      },
      () => {},
    );
    return () => {
      stale = true;
    };
  }, [open, positions]);
  const onPageSize = useCallback((index: number, w: number, h: number) => {
    setMeasured((m) => {
      const known = m.get(index);
      return known && known[0] === w && known[1] === h ? m : new Map(m).set(index, [w, h]);
    });
  }, []);
  const sizes = useMemo((): ReadonlyArray<readonly [number, number]> => {
    if (!positions) return [];
    if (positions.pages.length > 0) return positions.pages;
    const first = measured.get(0);
    if (!open || !first) return [];
    return Array.from({ length: open.pdf.numPages }, (_, i) => measured.get(i) ?? first);
  }, [positions, measured, open]);

  // ---- layout, and staying put when it changes ----
  const [view, setView] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    const measure = () => {
      // 0 while hidden (Listen mode): keep the last real size.
      if (wrap.clientWidth === 0) return;
      setView((v) =>
        v.width === wrap.clientWidth && v.height === wrap.clientHeight
          ? v
          : { width: wrap.clientWidth, height: wrap.clientHeight },
      );
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(wrap);
    return () => ro.disconnect();
  }, []);

  const [zoom, setZoomState] = useState(loadPagesZoom);
  const layout = useMemo<PageLayout>(() => layoutPages(sizes, view.width, zoom), [sizes, view.width, zoom]);
  const ready = view.width > 0 && layout.pages.length > 0 && !error;

  const [range, setRange] = useState<[number, number]>([0, -1]);
  const layoutRef = useRef(layout);
  /** What was at `at` (px from the top of the view) before the layout changed. */
  const spotNow = useRef<{ spot: Spot; at: number; x: number } | null>(null);

  const updateRange = useCallback(() => {
    const wrap = wrapRef.current;
    const l = layoutRef.current;
    if (!wrap || wrap.clientHeight === 0 || l.pages.length === 0) return;
    const h = wrap.clientHeight;
    const next = pagesNear(l, wrap.scrollTop, h, h * 0.75);
    setRange((r) => (r[0] === next[0] && r[1] === next[1] ? r : next));
  }, []);

  const rememberSpot = useCallback((at: number, x: number) => {
    const wrap = wrapRef.current;
    if (!wrap || layoutRef.current.pages.length === 0) return;
    spotNow.current = {
      spot: spotAt(layoutRef.current, wrap.scrollTop + at),
      at,
      x,
    };
  }, []);

  useLayoutEffect(() => {
    const wrap = wrapRef.current;
    const before = layoutRef.current;
    layoutRef.current = layout;
    if (!wrap || !ready) return;
    const kept = spotNow.current;
    if (kept && before !== layout && before.pages.length > 0) {
      const left = wrap.scrollLeft;
      wrap.scrollTop = yOfSpot(layout, kept.spot) - kept.at;
      if (before.pageWidth !== layout.pageWidth) {
        const edge = (l: PageLayout) => Math.max(PAGE_PADDING, (wrap.clientWidth - l.pageWidth) / 2);
        const across = (left + kept.x - edge(before)) / before.pageWidth;
        wrap.scrollLeft = edge(layout) + across * layout.pageWidth - kept.x;
      }
    }
    rememberSpot(0, wrap.clientWidth / 2);
    updateRange();
  }, [layout, ready, rememberSpot, updateRange]);

  // ---- zoom ----
  /** `at`: the point of the view (px) that stays where it is. */
  const setZoom = useCallback(
    (next: number, at?: { x: number; y: number }) => {
      const wrap = wrapRef.current;
      if (wrap) rememberSpot(at?.y ?? wrap.clientHeight / 2, at?.x ?? wrap.clientWidth / 2);
      const z = clampZoom(next);
      storePagesZoom(z);
      setZoomState(z);
    },
    [rememberSpot],
  );
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;
  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    // Ctrl + wheel, which is also what a pinch on a touchpad sends. Not
    // passive: the browser would zoom the whole app.
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      const box = wrap.getBoundingClientRect();
      const px = e.deltaMode === 1 ? e.deltaY * 20 : e.deltaY;
      const factor = Math.exp(-Math.max(-60, Math.min(60, px)) / 300);
      zoomRef.current = clampZoom(zoomRef.current * factor);
      setZoom(zoomRef.current, { x: e.clientX - box.left, y: e.clientY - box.top });
    };
    wrap.addEventListener("wheel", onWheel, { passive: false });
    return () => wrap.removeEventListener("wheel", onWheel);
  }, [setZoom]);

  // ---- scrolling to sentences ----
  /** Where the last jump ended, and the sentence it was for. Until the reader
   * scrolls on, that is "where we are": what else is at the top of the screen
   * (the end of the previous chapter, or the column next to it) isn't. */
  const jump = useRef<{ top: number; id: string | null } | null>(null);
  const scrollToSentence = useCallback(
    (id: string, where: "center" | "top", smooth: boolean): boolean => {
      const wrap = wrapRef.current;
      const l = layoutRef.current;
      const place = placeOfSentence(text, byPage, positions ?? NO_POSITIONS, id);
      const box = place && l.pages[place.page];
      if (!wrap || !place || !box || wrap.clientHeight === 0) return false;
      const { rect } = place;
      const h = wrap.clientHeight;
      let top: number;
      if (!rect) {
        // Only the page is known: fine as long as it fills the middle.
        const middle = wrap.scrollTop + h / 2;
        if (where === "center" && middle >= box.top && middle <= box.top + box.height) return true;
        top = box.top - PAGE_PADDING;
      } else if (where === "top") {
        top = box.top + rect.y * box.height - PAGE_PADDING;
      } else {
        top = box.top + (rect.y + rect.h / 2) * box.height - h / 2;
      }
      let left = wrap.scrollLeft;
      if (rect && l.pageWidth + 2 * PAGE_PADDING > wrap.clientWidth) {
        const x0 = PAGE_PADDING + rect.x * l.pageWidth;
        const x1 = x0 + rect.w * l.pageWidth;
        if (x0 < left || x1 > left + wrap.clientWidth) left = x0 - PAGE_PADDING;
      }
      // Far away, smooth scrolling would only race past pages.
      const near = Math.abs(top - wrap.scrollTop) < 1.5 * h;
      wrap.scrollTo({ top, left, behavior: smooth && near ? "smooth" : "auto" });
      jump.current = where === "top" ? { top: wrap.scrollTop, id } : null;
      return true;
    },
    [text, byPage, positions],
  );

  const sentenceAtTop = useCallback((): string | null => {
    const wrap = wrapRef.current;
    if (!wrap || layoutRef.current.pages.length === 0) return null;
    const j = jump.current;
    if (j?.id && Math.abs(wrap.scrollTop - j.top) < 2) return j.id;
    return sentenceAtSpot(text, byPage, spotAt(layoutRef.current, wrap.scrollTop));
  }, [text, byPage]);
  useEffect(() => {
    spotRef.current = sentenceAtTop;
    return () => {
      spotRef.current = null;
    };
  }, [spotRef, sentenceAtTop]);

  const { chapterOfSentence, sentenceStart } = useMemo(() => {
    const chapters = new Map<string, string>();
    const starts = new Map<string, number>();
    for (const b of text.blocks) {
      for (const s of b.sentences) {
        chapters.set(s.id, b.chapter_id);
        starts.set(s.id, s.char_start);
      }
    }
    return { chapterOfSentence: chapters, sentenceStart: starts };
  }, [text]);

  // The chapter this view itself made current (or already shows): a change to
  // any other one comes from the chapter list, and is gone to.
  const shownChapter = useRef(currentChapterId);
  const landed = useRef(false);
  const lastNonce = useRef(recenterNonce);
  const lastFocusMode = useRef(focusMode);
  const startAtRef = useRef(startAt);

  useEffect(() => {
    if (!ready || hidden) return;
    const pressed = lastNonce.current !== recenterNonce;
    const refocused = lastFocusMode.current !== focusMode;
    lastNonce.current = recenterNonce;
    lastFocusMode.current = focusMode;

    if (!landed.current) {
      const first = startAtRef.current;
      const target = first ?? currentSentenceId;
      landed.current = true;
      shownChapter.current = currentChapterId;
      if (first) setFollowing(false);
      else if (target) setFollowing(true);
      if (target) {
        scrollToSentence(target, first ? "top" : "center", false);
        return;
      }
      // Nothing played yet: the chapter the book opens at.
      const chapterStart = text.blocks.find((b) => b.chapter_id === currentChapterId && b.sentences.length > 0);
      if (chapterStart && currentChapterId !== text.chapters[0]?.id) {
        scrollToSentence(chapterStart.sentences[0].id, "top", false);
      }
      return;
    }

    const here = currentSentenceId ? chapterOfSentence.get(currentSentenceId) : undefined;
    if (currentChapterId !== shownChapter.current) {
      shownChapter.current = currentChapterId;
      if (currentChapterId !== here && !pressed) {
        const start = text.blocks.find((b) => b.chapter_id === currentChapterId && b.sentences.length > 0);
        setFollowing(false);
        if (start) {
          scrollToSentence(start.sentences[0].id, "top", false);
        } else {
          // A chapter without text (only a figure, say): its page.
          const page = text.chapters.find((c) => c.id === currentChapterId)?.start_page;
          const box = page !== undefined ? layoutRef.current.pages[page] : undefined;
          const wrap = wrapRef.current;
          if (box && wrap) {
            wrap.scrollTo({ top: box.top - PAGE_PADDING });
            jump.current = { top: wrap.scrollTop, id: null };
          }
        }
        return;
      }
      if (!pressed && currentSentenceId) setFollowing(true);
    }
    if (!currentSentenceId) return;
    if (pressed || refocused) setFollowing(true);
    if (!useReaderStore.getState().followingPlayback) return;
    scrollToSentence(currentSentenceId, "center", !refocused);
  }, [
    ready,
    hidden,
    currentSentenceId,
    currentChapterId,
    recenterNonce,
    focusMode,
    text,
    chapterOfSentence,
    scrollToSentence,
    setFollowing,
  ]);

  // Scrolling by hand: stop following, and let the chapter list (and a switch
  // back to the text) know which chapter is on screen.
  useManualScroll(
    elementOf(wrapRef),
    useCallback(() => setFollowing(false), [setFollowing]),
  );
  const browseChapter = player.browseChapter;
  const settle = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => void (settle.current && clearTimeout(settle.current)), []);
  const onScroll = useCallback(() => {
    const wrap = wrapRef.current;
    if (!wrap || wrap.clientHeight === 0) return;
    rememberSpot(0, wrap.clientWidth / 2);
    updateRange();
    if (settle.current) clearTimeout(settle.current);
    settle.current = setTimeout(() => {
      const { followingPlayback, currentChapterId: now } = useReaderStore.getState();
      if (followingPlayback || !landed.current) return;
      if (jump.current && Math.abs(wrap.scrollTop - jump.current.top) < 2) return;
      const id = sentenceAtTop();
      const chapter = id ? chapterOfSentence.get(id) : undefined;
      if (!chapter || chapter === now) return;
      shownChapter.current = chapter;
      browseChapter(chapter);
    }, 150);
  }, [rememberSpot, updateRange, sentenceAtTop, chapterOfSentence, browseChapter]);

  // Pages came or went. `RecenterButton` looks on every scroll whether the
  // current sentence is on screen, and after a jump there is no scroll left
  // by the time its page exists.
  useEffect(() => {
    if (ready) wrapRef.current?.dispatchEvent(new Event("scroll"));
  }, [ready, range, byPage]);

  // ---- clicks, hover, bookmarks ----
  const seekToSentence = player.seekToSentence;
  const onClick = useCallback(
    (e: ReactMouseEvent) => {
      const id = sentenceIdAt(e.target);
      if (!id) return;
      setFollowing(true);
      // With its place in the text, so that playback starts at this sentence
      // and not at the start of the audio part it is in.
      const start = sentenceStart.get(id);
      if (start === undefined) seekToSentence(id);
      else seekToSentence(id, start);
    },
    [setFollowing, seekToSentence, sentenceStart],
  );
  const [hovered, setHovered] = useState<string | null>(null);
  const onPointerOver = useCallback((e: ReactPointerEvent) => {
    if (e.pointerType !== "touch") setHovered(sentenceIdAt(e.target));
  }, []);

  const bookmarkItems = useBookmarksStore((s) => s.items);
  const { covered, bookmarkBySentence } = useMemo(() => {
    const ids = new Set<string>();
    const bySentence = new Map<string, string>();
    if (bookmarkItems.length > 0) {
      const order = sentenceOrder(text);
      for (const bm of bookmarkItems) {
        if (bm.lost) continue;
        for (const id of coveredSentenceIds(bm, text, order)) {
          ids.add(id);
          if (!bySentence.has(id)) bySentence.set(id, bm.id);
        }
      }
    }
    return { covered: ids as ReadonlySet<string>, bookmarkBySentence: bySentence };
  }, [bookmarkItems, text]);
  const { onContextMenu, menu } = useSentenceContextMenu(wrapRef, bookmarkBySentence);

  const pages = [];
  if (ready) {
    for (let i = range[0]; i <= Math.min(range[1], layout.pages.length - 1); i++) {
      const rects = byPage.get(i) ?? NO_RECTS;
      const has = (id: string | null) => id !== null && rects.some((r) => r.sentenceId === id);
      pages.push(
        <PdfPage
          key={i}
          pdf={open?.pdf ?? null}
          index={i}
          box={layout.pages[i]}
          width={layout.pageWidth}
          rects={rects}
          // Only the pages these are on get them, so that the others don't
          // render again with every sentence.
          current={has(currentSentenceId) ? currentSentenceId : null}
          hovered={has(hovered) ? hovered : null}
          bookmarked={covered.size > 0 ? covered : NO_IDS}
          onSize={onPageSize}
        />,
      );
    }
  }

  return (
    <>
      <div
        className="reader-column-wrap page-view"
        ref={wrapRef}
        hidden={hidden}
        tabIndex={0}
        role="region"
        aria-label="Pages"
        onScroll={onScroll}
        onClick={onClick}
        onPointerOver={onPointerOver}
        onPointerLeave={() => setHovered(null)}
        onContextMenu={onContextMenu}
      >
        {error ? (
          <div className="page-view-message" role="alert">
            <p>{error}</p>
            <Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
              Try again
            </Button>
          </div>
        ) : ready ? (
          <div
            className="page-view-pages"
            data-highlight-sentence={highlightSentence ? undefined : "off"}
            data-highlight-strength={strength}
            style={{ height: layout.height, width: layout.pageWidth + 2 * PAGE_PADDING }}
          >
            {pages}
          </div>
        ) : (
          <p className="page-view-message" role="status">
            Opening the pages…
          </p>
        )}
        {menu}
      </div>
      {!hidden && ready && (
        <div className="page-zoom" role="group" aria-label="Zoom">
          <IconButton variant="quiet" label="Zoom out" title="Zoom out" disabled={zoom <= MIN_ZOOM} onClick={() => setZoom(nextZoom(zoom, -1))}>
            −
          </IconButton>
          <Button variant="ghost" aria-label={`Zoom ${Math.round(zoom * 100)}%, fit to width`} title="Fit to width" onClick={() => setZoom(1)}>
            {Math.round(zoom * 100)}%
          </Button>
          <IconButton variant="quiet" label="Zoom in" title="Zoom in" disabled={zoom >= MAX_ZOOM} onClick={() => setZoom(nextZoom(zoom, 1))}>
            +
          </IconButton>
        </div>
      )}
      {!hidden && ready && positions !== null && Object.keys(positions.sentences).length === 0 && <NoPositionsNote />}
    </>
  );
}

function sentenceIdAt(target: EventTarget | null): string | null {
  return target instanceof Element ? (target.closest("[data-sentence-id]")?.getAttribute("data-sentence-id") ?? null) : null;
}

/** For a book imported before Kotoba kept track of where sentences are. */
function NoPositionsNote() {
  const partial = useReaderStore((s) => s.textPartial);
  const [closed, setClosed] = useState(false);
  if (closed) return null;
  return (
    <div className="page-view-note" role="status">
      <span>
        {partial
          ? "The spoken sentence is highlighted here once the whole book has been prepared."
          : "To highlight the spoken sentence on the page, choose Re-extract text in this book’s menu in the library."}
      </span>
      <Button size="sm" onClick={() => setClosed(true)}>
        OK
      </Button>
    </div>
  );
}

interface PdfPageProps {
  pdf: PDFDocumentProxy | null;
  index: number;
  box: PageBox;
  width: number;
  rects: SentenceRect[];
  current: string | null;
  hovered: string | null;
  bookmarked: ReadonlySet<string>;
  onSize: (index: number, width: number, height: number) => void;
}

const pct = (v: number) => `${v * 100}%`;

const PdfPage = memo(function PdfPage({ pdf, index, box, width, rects, current, hovered, bookmarked, onSize }: PdfPageProps) {
  const holderRef = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!pdf) return;
    let stale = false;
    let page: PDFPageProxy | null = null;
    let task: RenderTask | null = null;
    // The old canvas stays, stretched, until the new one is drawn.
    const timer = setTimeout(() => {
      void (async () => {
        try {
          page = await pdf.getPage(index + 1);
          if (stale) return;
          const natural = page.getViewport({ scale: 1 });
          onSize(index, natural.width, natural.height);
          const cssHeight = (width * natural.height) / natural.width;
          const dpr = Math.min(window.devicePixelRatio || 1, Math.sqrt(MAX_CANVAS_PIXELS / (width * cssHeight)));
          const viewport = page.getViewport({ scale: (width * dpr) / natural.width });
          const canvas = document.createElement("canvas");
          canvas.width = Math.round(viewport.width);
          canvas.height = Math.round(viewport.height);
          task = page.render({ canvas, viewport });
          await task.promise;
          if (stale) {
            canvas.width = canvas.height = 0;
            return;
          }
          emptyHolder(holderRef.current);
          holderRef.current?.append(canvas);
          setFailed(false);
        } catch (err) {
          if (stale) return;
          console.error(`[pages] page ${index + 1}`, err);
          setFailed(true);
        }
      })();
    }, DRAW_DELAY_MS);
    return () => {
      stale = true;
      clearTimeout(timer);
      task?.cancel();
    };
  }, [pdf, index, width, onSize]);

  // Scrolled away: give the memory back now, not when it is collected.
  useEffect(() => {
    const holder = holderRef.current;
    return () => {
      emptyHolder(holder);
      pdf?.getPage(index + 1).then(
        (p) => p.cleanup(),
        () => {},
      );
    };
  }, [pdf, index]);

  return (
    <div className="pdf-page" data-page={index} style={{ top: box.top, height: box.height, width }} aria-label={`Page ${index + 1}`} role="group">
      <div className="pdf-page-canvas" ref={holderRef} aria-hidden />
      {failed && <p className="pdf-page-failed">This page can&apos;t be shown</p>}
      {rects.map((r, i) => (
        <span
          key={i}
          className={`page-sentence${r.sentenceId === current ? " current-sentence" : ""}${
            r.sentenceId === hovered ? " hovered" : ""
          }${bookmarked.has(r.sentenceId) ? " bookmarked" : ""}`}
          data-sentence-id={r.sentenceId}
          style={{ left: pct(r.x), top: pct(r.y), width: pct(r.w), height: pct(r.h) }}
        />
      ))}
    </div>
  );
});

function emptyHolder(holder: HTMLElement | null): void {
  holder?.querySelectorAll("canvas").forEach((c) => {
    c.width = c.height = 0;
    c.remove();
  });
}
