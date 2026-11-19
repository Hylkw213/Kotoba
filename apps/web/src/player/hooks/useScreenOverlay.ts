/** Feeds the current sentence to the desktop screen overlay (see
 * `player/screenOverlay.ts`). Does nothing in a plain browser. */

import { useEffect, useRef, useSyncExternalStore } from "react";
import { getDesktopBridge } from "../../lib/desktop";
import { loadStoredScreenOverlay, subscribeScreenOverlay } from "../../lib/screenOverlay";
import type { Chunk, DocumentText } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import { ScreenOverlayPublisher } from "../screenOverlay";
import { blockMapFor, sentenceMapFor } from "../playerRuntime";
import { chunkForSentence, orderedSentenceIds } from "../textIndex";

const orderCache = new WeakMap<Chunk[], { ids: string[]; pos: Map<string, number> }>();

/** The sentence before `sentenceId` in document (chunk) order, or null. */
export function previousSentenceId(chunks: Chunk[], sentenceId: string | null): string | null {
  if (!sentenceId) return null;
  let o = orderCache.get(chunks);
  if (!o) {
    const ids = orderedSentenceIds(chunks);
    const pos = new Map<string, number>();
    ids.forEach((id, i) => {
      if (!pos.has(id)) pos.set(id, i);
    });
    o = { ids, pos };
    orderCache.set(chunks, o);
  }
  const i = o.pos.get(sentenceId);
  return i !== undefined && i > 0 ? o.ids[i - 1] : null;
}

/** Char range of word `wordIndex` within the sentence's text (same mapping
 * as TextView's `buildSentenceSegments`: word offsets are chunk-relative,
 * sentence offsets global). null if unknown / outside the sentence. */
export function wordRangeInSentence(
  text: DocumentText | null,
  chunks: Chunk[],
  sentenceId: string | null,
  wordIndex: number | null,
  wordsOf: (chunkId: string) => { char_start: number; char_end: number }[] | undefined = (id) =>
    decodedChunks.get(id)?.words,
): { start: number; end: number } | null {
  if (!text || !sentenceId || wordIndex === null || wordIndex < 0) return null;
  const s = sentenceMapFor(text).get(sentenceId);
  const chunk = chunkForSentence(chunks, sentenceId);
  const w = chunk ? wordsOf(chunk.id)?.[wordIndex] : undefined;
  if (!s || !chunk || !w) return null;
  const start = Math.max(chunk.char_start + w.char_start, s.char_start) - s.char_start;
  const end = Math.min(chunk.char_start + w.char_end, s.char_end) - s.char_start;
  return end > start ? { start, end } : null;
}

export function sentenceText(
  text: Parameters<typeof sentenceMapFor>[0],
  sentenceId: string | null,
): string {
  if (!text || !sentenceId) return "";
  const s = sentenceMapFor(text).get(sentenceId);
  const block = s && blockMapFor(text).get(s.block_id);
  if (!s || !block) return "";
  return block.text.slice(s.char_start - block.char_start, s.char_end - block.char_start);
}

export function useScreenOverlay(): void {
  const enabled = useSyncExternalStore(subscribeScreenOverlay, loadStoredScreenOverlay, () => false);
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const sentenceId = useAudioStore((s) => s.currentSentenceId);
  const wordIndex = useAudioStore((s) => s.currentWordIndex);
  const playbackState = useAudioStore((s) => s.playbackState);
  const publisher = useRef<ScreenOverlayPublisher | null>(null);
  if (!publisher.current) publisher.current = new ScreenOverlayPublisher(getDesktopBridge);

  useEffect(() => {
    publisher.current?.update({
      enabled,
      active: playbackState === "playing" || playbackState === "buffering" || playbackState === "seeking",
      text: doc ? sentenceText(text, sentenceId) : "",
      title: doc?.title ?? "",
      prev: doc ? sentenceText(text, previousSentenceId(chunks, sentenceId)) : "",
      word: doc ? wordRangeInSentence(text, chunks, sentenceId, wordIndex) : null,
    });
  }, [enabled, doc, text, chunks, sentenceId, wordIndex, playbackState]);

  // Hide on teardown (provider unmount).
  useEffect(() => () => publisher.current?.hide(), []);
}
