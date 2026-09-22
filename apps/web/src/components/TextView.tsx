import { memo, useEffect, useMemo, useRef, type ReactNode } from "react";
import type { Block, Chunk, DocumentText, Sentence, WordTiming } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { usePlayer } from "../player/PlayerContext";
import { chunkForSentence } from "../player/textIndex";
import { docImageUrl } from "../api/client";

/** How long the reader waits, after the last manual scroll signal
 * (wheel/touch), before auto-follow catches back up to the live sentence
 * — see the effect below. Exported for `TextView.autoScroll.test.tsx`. */
export const RESUME_FOLLOWING_IDLE_MS = 4000;

/** Renders ONLY the given chapter's blocks, one `<span data-sentence-id>`
 * per sentence. The ACTIVE sentence (per the audio store) additionally
 * renders one `<span>` per word (so the current word can be highlighted)
 * — every other sentence stays a single span, keeping the DOM small per
 * the plan. Skippable blocks are muted; a block currently skipped by a
 * skip_* toggle is muted more strongly and won't be visited during
 * playback (see `player/Prefetcher.ts`'s `isChunkSkipped`).
 *
 * `docId` is optional — only used for rendering embedded images (passed
 * to `docImageUrl` to build the fetch URL).
 */
export function TextView({ text, chapterId, docId }: { text: DocumentText; chapterId: string; docId?: string }) {
  const blocks = useMemo(
    () => text.blocks.filter((b) => b.chapter_id === chapterId),
    [text, chapterId],
  );
  const chunks = useReaderStore((s) => s.chunks);
  const focusMode = useReaderStore((s) => s.focusMode);
  const recenterNonce = useReaderStore((s) => s.recenterNonce);
  const currentSentenceId = useAudioStore((s) => s.currentSentenceId);
  const currentWordIndex = useAudioStore((s) => s.currentWordIndex);
  const player = usePlayer();

  // sentence id -> owning block id, so the render below can hand the
  // highlight props to exactly one block (see the `blocks.map` comment).
  const blockIdForSentence = useMemo(() => {
    const map = new Map<string, string>();
    for (const b of blocks) for (const sentence of b.sentences) map.set(sentence.id, b.id);
    return map;
  }, [blocks]);
  const activeBlockId = currentSentenceId ? blockIdForSentence.get(currentSentenceId) : undefined;

  // ---- auto-scroll-to-follow-playback (Spotify synced-lyrics style) ----
  // Keeps the active sentence roughly centered as playback advances.
  // `didInitialScrollRef` remembers the chapter we've already landed on,
  // so this only fires the (instant, unconditional) "land on my saved
  // position" jump once per chapter open; every later `currentSentenceId`
  // change during ordinary playback smooth-scrolls instead, and ONLY
  // while `followingRef` is true.
  //
  // A real user scroll (wheel or touch — the two that can't be confused
  // with our own `scrollIntoView` calls, which never fire either event)
  // immediately flips `followingRef` off, so reading ahead/back isn't
  // fought on every sentence change. Following resumes on its own,
  // catching back up to the live sentence, after `RESUME_FOLLOWING_IDLE_MS`
  // of no further manual scrolling — mirroring how Spotify's synced
  // lyrics view un-pins while you scroll it and snaps back once you stop.
  const didInitialScrollRef = useRef<string | null>(null);
  const followingRef = useRef(true);
  const resumeTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const currentSentenceIdRef = useRef(currentSentenceId);
  currentSentenceIdRef.current = currentSentenceId;

  useEffect(() => {
    const container = document.querySelector<HTMLElement>(".reader-column-wrap");
    if (!container) return;

    function onManualScroll() {
      followingRef.current = false;
      if (resumeTimerRef.current) clearTimeout(resumeTimerRef.current);
      resumeTimerRef.current = setTimeout(() => {
        followingRef.current = true;
        const id = currentSentenceIdRef.current;
        if (!id) return;
        const el = document.querySelector<HTMLElement>(`[data-sentence-id="${id}"]`);
        el?.scrollIntoView({ block: "center", behavior: "smooth" });
      }, RESUME_FOLLOWING_IDLE_MS);
    }

    container.addEventListener("wheel", onManualScroll, { passive: true });
    container.addEventListener("touchmove", onManualScroll, { passive: true });
    return () => {
      container.removeEventListener("wheel", onManualScroll);
      container.removeEventListener("touchmove", onManualScroll);
      if (resumeTimerRef.current) clearTimeout(resumeTimerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!currentSentenceId) return;
    const el = document.querySelector<HTMLElement>(`[data-sentence-id="${currentSentenceId}"]`);
    if (!el) return; // sentence's span not rendered yet -- try again on the next update

    const isInitialLand = didInitialScrollRef.current !== chapterId;
    if (isInitialLand) {
      // Fresh chapter: always land, and don't carry a manual-scroll pause
      // over from whatever chapter was open before.
      followingRef.current = true;
    } else if (!followingRef.current) {
      return; // user is reading elsewhere in this chapter -- don't fight them
    }

    el.scrollIntoView({ block: "center", behavior: isInitialLand ? "auto" : "smooth" });
    didInitialScrollRef.current = chapterId;
  }, [chapterId, currentSentenceId]);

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
    followingRef.current = true;
    if (resumeTimerRef.current) clearTimeout(resumeTimerRef.current);
    // One frame late: the layout change is applied by React in the same
    // commit, but the column's new width/wrapping is only measurable after
    // the browser has laid it out again.
    const raf = requestAnimationFrame(() => {
      document
        .querySelector<HTMLElement>(`[data-sentence-id="${id}"]`)
        ?.scrollIntoView({ block: "center", behavior: "auto" });
    });
    return () => cancelAnimationFrame(raf);
  }, [focusMode]);

  // ---- explicit "take me back to what's being read" (player-bar button) ----
  // Same job the resume timer does, but on demand: the reader may have
  // scrolled chapters away from the voice, and `player.recenter()` has
  // already switched `chapterId` back if so. Following resumes, because
  // pressing the button IS the user saying they're done reading elsewhere.
  const lastRecenterNonceRef = useRef(recenterNonce);
  useEffect(() => {
    if (lastRecenterNonceRef.current === recenterNonce) return; // mount, not a press
    lastRecenterNonceRef.current = recenterNonce;
    const id = currentSentenceIdRef.current;
    if (!id) return;
    followingRef.current = true;
    if (resumeTimerRef.current) clearTimeout(resumeTimerRef.current);
    // One frame late, for the same reason the focus-mode effect is: when
    // the press also changed chapters, the new chapter's blocks are
    // committed in this render but not yet laid out.
    const raf = requestAnimationFrame(() => {
      document
        .querySelector<HTMLElement>(`[data-sentence-id="${id}"]`)
        ?.scrollIntoView({ block: "center", behavior: "smooth" });
    });
    return () => cancelAnimationFrame(raf);
  }, [recenterNonce]);

  if (blocks.length === 0) {
    return <div className="reader-empty">This chapter has no readable text.</div>;
  }

  return (
    <div className="reader-column">
      {blocks.map((block) => {
        // Only the block that OWNS the active sentence gets the highlight
        // props; every other block sees `null`/`null` and so keeps
        // referentially identical props from one word to the next, which
        // is what lets `BlockView`'s `memo` skip it. Without this the
        // whole chapter (600+ sentence spans in a real book) re-rendered
        // on every spoken word.
        const isActiveBlock = activeBlockId === block.id;
        return (
          <BlockView
            block={block}
            key={block.id}
            chunks={chunks}
            currentSentenceId={isActiveBlock ? currentSentenceId : null}
            currentWordIndex={isActiveBlock ? currentWordIndex : null}
            onSentenceClick={player.seekToSentence}
            isSkipped={player.isBlockSkipped(block.id)}
            wordsForChunk={player.wordsForChunk}
            docId={docId}
          />
        );
      })}
    </div>
  );
}

interface SentencesProps {
  block: Block;
  chunks: Chunk[];
  currentSentenceId: string | null;
  currentWordIndex: number | null;
  onSentenceClick: (sentenceId: string) => void;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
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
 * Robust against a malformed/overlapping word span (observed live: a
 * forced-alignment interpolation bug for a word outside the aligner's
 * vocabulary — e.g. a number — produced one entry that re-spans several
 * already-consumed words). `s` is clamped to never go backward from
 * `cursor`, so such an entry can't cause already-emitted text to be
 * re-sliced and duplicated in the rendered output; it's simply skipped
 * once clamping collapses it to empty. */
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

function ActiveSentenceContent({
  block,
  sentence,
  chunks,
  currentWordIndex,
  wordsForChunk,
}: {
  block: Block;
  sentence: Sentence;
  chunks: Chunk[];
  currentWordIndex: number | null;
  wordsForChunk: (chunkId: string) => WordTiming[] | undefined;
}): ReactNode {
  const plainText = block.text.slice(
    sentence.char_start - block.char_start,
    sentence.char_end - block.char_start,
  );
  const chunk = chunkForSentence(chunks, sentence.id);
  const words = chunk ? wordsForChunk(chunk.id) : undefined;
  if (!chunk || !words || words.length === 0) return plainText;

  const segments = buildSentenceSegments(block.text, block.char_start, sentence, chunk.char_start, words);
  if (segments.length === 0) return plainText;

  return segments.map((seg, i) =>
    seg.wordIndex === null ? (
      seg.text
    ) : (
      <span
        className={`word${seg.wordIndex === currentWordIndex ? " current-word" : ""}`}
        key={`w-${i}-${seg.wordIndex}`}
      >
        {seg.text}
      </span>
    ),
  );
}

function BlockSentences({
  block,
  chunks,
  currentSentenceId,
  currentWordIndex,
  onSentenceClick,
  wordsForChunk,
}: SentencesProps): ReactNode {
  const parts: ReactNode[] = [];
  let cursor = 0;
  for (const sentence of block.sentences) {
    const start = sentence.char_start - block.char_start;
    const end = sentence.char_end - block.char_start;
    if (start > cursor) {
      parts.push(block.text.slice(cursor, start));
    }
    const isActive = sentence.id === currentSentenceId;
    parts.push(
      <span
        className={`sentence${isActive ? " current-sentence" : ""}`}
        data-sentence-id={sentence.id}
        key={sentence.id}
        onClick={() => onSentenceClick(sentence.id)}
      >
        {isActive ? (
          <ActiveSentenceContent
            block={block}
            sentence={sentence}
            chunks={chunks}
            currentWordIndex={currentWordIndex}
            wordsForChunk={wordsForChunk}
          />
        ) : (
          block.text.slice(start, end)
        )}
      </span>,
    );
    cursor = end;
  }
  if (cursor < block.text.length) {
    parts.push(block.text.slice(cursor));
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
  return `${kind}${isSkipped ? " (skipped)" : ""}`;
}

interface BlockViewProps extends SentencesProps {
  isSkipped: boolean;
  docId?: string;
}

const BlockView = memo(function BlockView({
  block,
  chunks,
  currentSentenceId,
  currentWordIndex,
  onSentenceClick,
  isSkipped,
  wordsForChunk,
  docId,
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
      onSentenceClick={onSentenceClick}
      wordsForChunk={wordsForChunk}
    />
  );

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
      {block.skippable && (
        <span className="skippable-label">{skippableLabelText(block.kind, isSkipped)}</span>
      )}
      {content}
    </p>
  );
});
