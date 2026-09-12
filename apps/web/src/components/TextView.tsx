import type { ReactNode } from "react";
import type { Block, Chunk, DocumentText, Sentence, WordTiming } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { usePlayer } from "../player/PlayerContext";
import { chunkForSentence } from "../player/textIndex";

/** Renders ONLY the given chapter's blocks, one `<span data-sentence-id>`
 * per sentence. The ACTIVE sentence (per the audio store) additionally
 * renders one `<span>` per word (so the current word can be highlighted)
 * — every other sentence stays a single span, keeping the DOM small per
 * the plan. Skippable blocks are muted; a block currently skipped by a
 * skip_* toggle is muted more strongly and won't be visited during
 * playback (see `player/Prefetcher.ts`'s `isChunkSkipped`).
 */
export function TextView({ text, chapterId }: { text: DocumentText; chapterId: string }) {
  const blocks = text.blocks.filter((b) => b.chapter_id === chapterId);
  const chunks = useReaderStore((s) => s.chunks);
  const currentSentenceId = useAudioStore((s) => s.currentSentenceId);
  const currentWordIndex = useAudioStore((s) => s.currentWordIndex);
  const player = usePlayer();

  if (blocks.length === 0) {
    return <div className="reader-empty">This chapter has no readable text.</div>;
  }

  return (
    <div className="reader-column">
      {blocks.map((block) => (
        <BlockView
          block={block}
          key={block.id}
          chunks={chunks}
          currentSentenceId={currentSentenceId}
          currentWordIndex={currentWordIndex}
          onSentenceClick={player.seekToSentence}
          isSkipped={player.isBlockSkipped(block.id)}
          wordsForChunk={player.wordsForChunk}
        />
      ))}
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

  const relevant = words
    .map((w, idx) => ({
      idx,
      globalStart: chunk.char_start + w.char_start,
      globalEnd: chunk.char_start + w.char_end,
    }))
    .filter(({ globalStart, globalEnd }) => globalEnd > sentence.char_start && globalStart < sentence.char_end);

  if (relevant.length === 0) return plainText;

  const parts: ReactNode[] = [];
  let cursor = sentence.char_start;
  const toLocal = (globalOffset: number) => globalOffset - block.char_start;

  for (const { idx, globalStart, globalEnd } of relevant) {
    const s = Math.max(globalStart, sentence.char_start);
    const e = Math.min(globalEnd, sentence.char_end);
    if (s > cursor) parts.push(block.text.slice(toLocal(cursor), toLocal(s)));
    parts.push(
      <span className={`word${idx === currentWordIndex ? " current-word" : ""}`} key={`w-${idx}`}>
        {block.text.slice(toLocal(s), toLocal(e))}
      </span>,
    );
    cursor = e;
  }
  if (cursor < sentence.char_end) parts.push(block.text.slice(toLocal(cursor), toLocal(sentence.char_end)));
  return parts;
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

function BlockView({
  block,
  chunks,
  currentSentenceId,
  currentWordIndex,
  onSentenceClick,
  isSkipped,
  wordsForChunk,
}: SentencesProps & { isSkipped: boolean }) {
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
        <span className="skippable-label">
          {block.kind}
          {isSkipped ? " (skipped)" : ""}
        </span>
      )}
      {content}
    </p>
  );
}
