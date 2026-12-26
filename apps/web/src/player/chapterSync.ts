/** Keeps the reader's chapter in step with playback, and implements the
 * sidebar-browse / re-centre actions. Imperative functions over the
 * `PlayerRuntime` (no React) -- see `chapterBrowsing.ts` for the pure
 * state machine behind `browsingChapter`. */

import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import { nextBrowsingState, shouldSyncChapterOnPlayback } from "./chapterBrowsing";
import { chapterIdForChunk } from "./textIndex";
import { getBlockMap, getChunks, getSentenceMap, type PlayerRuntime } from "./playerRuntime";

/** Keeps `currentChapterId` in step with the chunk that is playing.
 *
 * The text view shows the whole book, so the sentence being read always has
 * an element to highlight; this only decides which chapter the reader is in.
 * Natural playback (`explicit` false) moves it only while the reader follows
 * the voice, so someone reading elsewhere isn't pulled away when the voice
 * crosses into the next chapter. An explicit seek (`explicit` true: a
 * sentence seek, a skip, a remote seek) into another chapter than the one on
 * screen goes there and follows the voice again, as opening that chapter did
 * when the reader showed one chapter at a time. */
export function syncChapterForChunk(rt: PlayerRuntime, chunkId: string, explicit = false): void {
  if (!shouldSyncChapterOnPlayback(rt.browsingChapter)) return;
  const reader = useReaderStore.getState();
  if (!explicit && !reader.followingPlayback) return;
  const chunk = getChunks().find((c) => c.id === chunkId);
  const chapterId = chapterIdForChunk(chunk, getBlockMap());
  if (chapterId && chapterId !== reader.currentChapterId) {
    if (explicit) reader.setFollowingPlayback(true);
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
 * chapter differs from whatever chapter is actually playing right now.
 * With `follow` (a pick in the chapter list), picking the playing chapter
 * goes back to the sentence being read (the reader follows the voice again)
 * and any other chapter opens at its start without following. The Pages
 * view reporting the chapter it scrolled to leaves following alone. */
export function browseChapter(rt: PlayerRuntime, chapterId: string, opts: { follow?: boolean } = {}): void {
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, {
    type: "sidebarClick",
    clickedChapterId: chapterId,
    playingChapterId: playingChunkChapterId(),
  });
  const reader = useReaderStore.getState();
  if (opts.follow) reader.setFollowingPlayback(!rt.browsingChapter && !!useAudioStore.getState().currentSentenceId);
  reader.setCurrentChapter(chapterId);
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

/** Re-centres the reader on the sentence being read (player bar button):
 * ends browsing, puts `currentChapterId` back on the voice's chapter, and
 * bumps the nonce `TextView`'s scroll effect watches. Deliberately NOT a
 * seek: nothing about playback changes. */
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
