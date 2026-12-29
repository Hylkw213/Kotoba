import { useEffect, useMemo } from "react";
import type { DocumentText } from "../api/types";
import { createReadingPlace } from "../lib/readingPlace";
import { usePlayer } from "../player/PlayerContext";
import { isActivePlaybackState } from "../player/playerRuntime";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";

const LOOK_EVERY_MS = 1000;

/** The last one that isn't skipped (the notes at the back needn't be read).
 * Not while the rest of the book is still being read in. */
function lastSentence(backwards: string[], blockOf: (id: string) => string, isBlockSkipped: (blockId: string) => boolean): string | null {
  if (useReaderStore.getState().currentDoc?.status !== "ready") return null;
  return backwards.find((id) => !isBlockSkipped(blockOf(id))) ?? null;
}

/** In the text; the pages of a PDF have no sentences to look for, so there
 * it is the bottom of the last page. */
function isOnScreen(sentenceId: string): boolean {
  const wrap = document.querySelector<HTMLElement>(".reader-column-wrap");
  if (!wrap) return false;
  const el = wrap.querySelector(`[data-sentence-id="${CSS.escape(sentenceId)}"]`);
  if (el) return el.getBoundingClientRect().bottom <= wrap.getBoundingClientRect().bottom;
  return wrap.scrollHeight > 0 && wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 4;
}

/** Reading without the voice moves the saved place along, so the book opens
 * there again and play starts there. `topSentence` says what is at the top
 * of the screen; `shown` is false when no text is (Listen mode). */
export function useReadingPlace(text: DocumentText | null, shown: boolean, topSentence: () => string | null): void {
  const player = usePlayer();
  const sentences = useMemo(() => {
    const map = new Map<string, { at: number; blockId: string }>();
    let at = 0;
    for (const b of text?.blocks ?? []) {
      for (const s of b.sentences) {
        map.set(s.id, { at, blockId: b.id });
        at += s.char_end - s.char_start;
      }
    }
    return map;
  }, [text]);

  useEffect(() => {
    if (!shown || sentences.size === 0) return;
    const place = createReadingPlace();
    const backwards = [...sentences.keys()].reverse();
    const timer = setInterval(() => {
      const { playbackState, currentSentenceId } = useAudioStore.getState();
      if (document.visibilityState !== "visible" || isActivePlaybackState(playbackState)) return place.reset();
      const id = topSentence();
      const top = id ? sentences.get(id) : undefined;
      const saved = currentSentenceId ? sentences.get(currentSentenceId) : undefined;
      if (!id || !top || !saved) return;
      const last = lastSentence(backwards, (s) => sentences.get(s)!.blockId, player.isBlockSkipped);
      const end = last && isOnScreen(last) ? { id: last, at: sentences.get(last)!.at } : null;
      const at = place.look(top.at, saved.at, performance.now(), end?.at);
      if (at === null) return;
      if (at === end?.at) player.readTo(end.id, true);
      else if (!player.isBlockSkipped(top.blockId)) player.readTo(id);
    }, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [shown, sentences, topSentence, player]);
}
