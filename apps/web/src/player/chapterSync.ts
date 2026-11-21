/** Keeps the reader's chapter in step with playback, and implements the
 * sidebar-browse / re-centre actions. Imperative functions over the
 * `PlayerRuntime` (no React) -- see `chapterBrowsing.ts` for the pure
 * state machine behind `browsingChapter`. */

import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import { nextBrowsingState, shouldSyncChapterOnPlayback } from "./chapterBrowsing";
import { chapterIdForChunk } from "./textIndex";
import { getBlockMap, getChunks, getSentenceMap, type PlayerRuntime } from "./playerRuntime";

/** Keeps `currentChapterId` (and therefore which chapter `TextView`
 * renders) in sync with whatever chunk is actually playing. Without this,
 * playback crossing a chapter boundary -- by an explicit seek OR by plain
 * forward playback running past the last sentence of a chapter -- leaves
 * `TextView` showing the OLD chapter's blocks: the newly-active sentence
 * has no `[data-sentence-id]` element there to attach the highlight to, so
 * it silently disappears until the user manually switches chapters. */
export function syncChapterForChunk(rt: PlayerRuntime, chunkId: string): void {
  if (!shouldSyncChapterOnPlayback(rt.browsingChapter)) return;
  const chunk = getChunks().find((c) => c.id === chunkId);
  const chapterId = chapterIdForChunk(chunk, getBlockMap());
  const reader = useReaderStore.getState();
  if (chapterId && chapterId !== reader.currentChapterId) {
    reader.setCurrentChapter(chapterId);
  }
}

/** The chapter of the chunk currently playing (or primed), or null. */
export function playingChunkChapterId(): string | null {
  const playingChunkId = useAudioStore.getState().currentChunkId;
  const playingChunk = playingChunkId ? getChunks().find((c) => c.id === playingChunkId) : undefined;
  return chapterIdForChunk(playingChunk, getBlockMap());
}

/** The sidebar calls this instead of `setCurrentChapter` directly -- it
 * additionally starts/stops "browsing" depending on whether the clicked
 * chapter differs from whatever chapter is actually playing right now. */
export function browseChapter(rt: PlayerRuntime, chapterId: string): void {
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, {
    type: "sidebarClick",
    clickedChapterId: chapterId,
    playingChapterId: playingChunkChapterId(),
  });
  useReaderStore.getState().setCurrentChapter(chapterId);
}

/** The chapter the *voice* is in right now: the highlighted sentence's
 * chapter, falling back to the playing chunk's (the sentence map is the
 * finer signal -- it's also set while idle at a restored position, where a
 * chunk is primed but nothing is playing). */
function playingChapterId(): string | null {
  const sentenceId = useAudioStore.getState().currentSentenceId;
  const sentence = sentenceId ? getSentenceMap().get(sentenceId) : undefined;
  const fromSentence = sentence ? getBlockMap().get(sentence.block_id)?.chapter_id : undefined;
  if (fromSentence) return fromSentence;
  return playingChunkChapterId();
}

/** Re-centres the reader on the sentence being read (player bar button).
 * Two halves, because the user can be away from the live sentence in two
 * ways: browsing another chapter entirely (fixed by ending browsing and
 * switching `currentChapterId` back -- `TextView` only renders one
 * chapter's blocks), and simply having scrolled within the right chapter
 * (fixed by the nonce, which `TextView`'s scroll effect watches).
 * Deliberately NOT a seek: nothing about playback changes. */
export function recenter(rt: PlayerRuntime): void {
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "explicitNav" });
  const chapterId = playingChapterId();
  const reader = useReaderStore.getState();
  if (chapterId && chapterId !== reader.currentChapterId) {
    reader.setCurrentChapter(chapterId);
  }
  reader.setFollowingPlayback(true);
  reader.requestRecenter();
}
