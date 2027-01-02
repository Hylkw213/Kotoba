/** The imperative playback actions behind `usePlayer()`: seeking, chapter
 * navigation, play/pause. Plain functions over the `PlayerRuntime` and the
 * stores (no React), so they can be shared by the context API, the Media
 * Session handlers and the cross-tab lock without closing over render
 * state. */

import { risingNow } from "../lib/risingNow";
import { useReaderStore } from "../store/reader";
import { useLearningStore } from "../store/learning";
import { decodedChunks, useAudioStore } from "../store/audio";
import { nextBrowsingState, nextChapterIdForNav } from "./chapterBrowsing";
import { syncChapterForChunk, playingChunkChapterId } from "./chapterSync";
import { ensurePrefetcherForSettings } from "./hooks/usePrefetch";
import { persistPositionNow } from "./hooks/usePositionPersistence";
import {
  defaultStartChunk,
  getBlockMap,
  getChunks,
  getDoc,
  getSentenceMap,
  getSkipPrefs,
  getSkipState,
  getText,
  isActivePlaybackState,
  isChunkSkipped,
  type PlayerRuntime,
  NOTHING_READ,
  nothingReadFrom,
  recordingStopsAt,
} from "./playerRuntime";
import { walkSeekOffset, type SeekWalkResult } from "./playbackMath";
import { wordsInUnits } from "../lib/codePoints";
import { audioUrl } from "../api/client";
import type { Chunk, DocumentText, Sentence, WordTiming } from "../api/types";
import { matchWordAtOffset } from "./wordMatch";
import {
  chapterIdForChunk,
  chunkForSentence,
  isBlockSkipped,
  offsetForSentenceInChunk,
  orderedSentenceIds,
} from "./textIndex";
import { skipBackS, skipForwardS } from "./skipIntervals";
import { applyRewind, rewindForResume, snapToSentenceStart } from "./autoRewind";

/** A seek, skip or position change by the user cancels a pending
 * auto-rewind (they chose a spot). Leaves "playing" alone: the next pause
 * records its own time. */
function markMoved(rt: PlayerRuntime): void {
  rt.moves += 1;
  rt.movedAt = isActivePlaybackState(useAudioStore.getState().playbackState) ? null : risingNow();
  rt.readWithoutVoice = false;
  rt.playFrom = null;
  if (rt.resume?.kind !== "playing") rt.resume = { kind: "moved" };
}

/** Latest-click-wins token: bumped by every `seekToSentence`, so the result
 * of an earlier in-flight timings fetch is discarded. */
let seekToken = 0;
const TIMINGS_FETCH_TIMEOUT_MS = 3000;

/** The chunk containing document-global offset `g` (a sentence can span
 * several chunks, so this is NOT always the sentence's first chunk). */
function chunkAtOffset(chunks: ReturnType<typeof getChunks>, g: number) {
  return chunks.find((c) => g >= c.char_start && g < c.char_end);
}

/** Word timings for a chunk whose audio isn't decoded yet, straight from the
 * api's `.json` route (same URL the Prefetcher uses). Null on any failure
 * (not ready: 404/409/410, timeout, network). */
async function fetchChunkWords({ id: chunkId, text }: Chunk): Promise<WordTiming[] | null> {
  const d = getDoc();
  const key = useAudioStore.getState().settingsKey;
  if (!d || !key) return null;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), TIMINGS_FETCH_TIMEOUT_MS);
  try {
    const res = await fetch(audioUrl(d.id, chunkId, key, "json"), { signal: ctl.signal });
    if (!res.ok) return null;
    const meta = (await res.json()) as { words?: WordTiming[] };
    return meta.words ? wordsInUnits(meta.words, text) : null;
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/** `charOffset` (document-global) is an optional click position inside the
 * sentence. It is resolved against the chunk that CONTAINS it (a long
 * sentence spans several chunks) and matched to a word timing there (see
 * `wordMatch.ts`). If that chunk's timings aren't decoded yet they are
 * fetched first (<=3 s), and then EXACTLY ONE seek is issued -- never a
 * seek to the chunk start followed by a refining second seek (that raced
 * the first seek's MediaSource append and wedged playback in "buffering").
 * No match / failed fetch: sentence start, or for a click in a later chunk
 * that chunk's start. A newer call supersedes an unfinished one. */
export function seekToSentence(
  rt: PlayerRuntime,
  sentenceId: string,
  charOffset?: number,
  opts: { keepPaused?: boolean } = {},
): void {
  const sentenceChunk = chunkForSentence(getChunks(), sentenceId);
  if (!sentenceChunk || !rt.engine) return;
  markMoved(rt);
  const clickChunk = charOffset !== undefined ? chunkAtOffset(getChunks(), charOffset) : undefined;
  const chunk = clickChunk ?? sentenceChunk;
  const token = ++seekToken;
  const decoded = decodedChunks.get(chunk.id)?.words;
  if (charOffset === undefined && !decoded && rt.engine.getBufferedChunkIds().includes(chunk.id)) {
    // Its audio is still loaded, its word times are not: without them the
    // sentence would start where the part does, sentences too early.
    const start = getSentenceMap().get(sentenceId)?.char_start;
    if (start !== undefined && start > chunk.char_start) charOffset = start;
  }
  if (charOffset === undefined || decoded) {
    performSeek(rt, sentenceId, sentenceChunk, chunk, charOffset, decoded, opts.keepPaused);
    return;
  }
  void fetchChunkWords(chunk).then((words) => {
    if (token !== seekToken || !rt.engine) return;
    performSeek(rt, sentenceId, sentenceChunk, chunk, charOffset, words ?? undefined, opts.keepPaused);
  });
}

/** Where a sentence starts in its chunk's audio; 0 when that isn't loaded. */
function startOfSentence(chunk: Chunk, s: { id: string; char_start: number; char_end: number }): number {
  return offsetForSentenceInChunk(chunk, { id: s.id, charStart: s.char_start, charEnd: s.char_end }, decodedChunks.get(chunk.id)?.words);
}

function performSeek(
  rt: PlayerRuntime,
  sentenceId: string,
  sentenceChunk: Chunk,
  chunk: Chunk,
  charOffset: number | undefined,
  words: WordTiming[] | undefined,
  keepPaused = false,
): void {
  if (!rt.engine) return;
  markMoved(rt);
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "explicitNav" });
  syncChapterForChunk(rt, chunk.id, true);
  const wasActive = isActivePlaybackState(rt.engine.getState());
  const sentence = getSentenceMap().get(sentenceId);
  if (nothingReadFrom(chunk.id)) {
    // Nothing to play: only the place, on this very sentence.
    if (wasActive) rt.engine.pause();
    moveSpot(rt, chunk, 0, sentenceId);
    persistPositionNow(rt);
    useReaderStore.getState().setNotice(NOTHING_READ);
    return;
  }
  let offset = 0;
  if (chunk.id === sentenceChunk.id && sentence) {
    offset = offsetForSentenceInChunk(
      chunk,
      { id: sentenceId, charStart: sentence.char_start, charEnd: sentence.char_end },
      words,
    );
  }
  let wordIndex: number | null = null;
  if (charOffset !== undefined && words) {
    const m = matchWordAtOffset(chunk.text, charOffset - chunk.char_start, words);
    if (m) {
      offset = m.word.s;
      wordIndex = m.index;
    }
  }
  // Seed the store at the seek target, exactly as the initial prime does.
  // The Highlighter can't name a sentence until this chunk's audio is
  // decoded -- which may never happen, if the seek lands on a chunk that
  // still has to be synthesized -- so until then `currentSentenceId` would
  // still be the sentence the user just LEFT, and any save in that window
  // (leaving the reader, closing the tab, the 5s tick) would write that
  // stale sentence as the reading position instead of the one they clicked.
  // The offset first: the stop timer looks as soon as the chunk changes.
  rt.jumpedTo = chunk.id;
  useAudioStore.getState().setPositionOffset(offset);
  useAudioStore.getState().setPosition(chunk.id, sentenceId, wordIndex, offset);
  rt.prefetcher?.resetDeliveryAnchor(chunk.id);
  rt.lastPlayheadChunk = chunk.id;
  // Not loaded yet: where the word or the sentence starts comes with its audio.
  const inChunk = chunk.id === sentenceChunk.id;
  const later = !words && (charOffset ?? (inChunk ? sentence?.char_start : undefined) ?? 0) > chunk.char_start;
  if (later) {
    rt.engine.seekToChunk(chunk.id, offset, {
      resolveOffsetS: () => {
        const now = decodedChunks.get(chunk.id)?.words;
        const word = now && charOffset !== undefined ? matchWordAtOffset(chunk.text, charOffset - chunk.char_start, now) : null;
        return word?.word.s ?? (inChunk && sentence ? startOfSentence(chunk, sentence) : 0);
      },
    });
  }
  else rt.engine.seekToChunk(chunk.id, offset);
  rt.prefetcher?.setPlayhead(chunk.id);
  // Expected behavior: clicking a sentence seeks AND starts playback if the
  // player wasn't already active -- but only when it wasn't. If it WAS
  // playing, `seekToChunk` already leaves the engine trying to reach the new
  // target on its own (`isPlaying` stays true across a seek), so calling
  // `play()` again would be a no-op at best.
  if (!wasActive && !keepPaused) {
    rt.gap?.cancel(); // a listening mode's pause between two sentences
    rt.gap = null;
    rt.engine.play();
  }
}

export function seekRelativeSentence(rt: PlayerRuntime, dir: 1 | -1): void {
  const curId = useAudioStore.getState().currentSentenceId;
  // Not the notes, captions and so on that are skipped.
  const ids = orderedSentenceIds(getChunks().filter((c) => !isChunkSkipped(c) || (curId !== null && c.sentence_ids.includes(curId))));
  if (ids.length === 0) return;
  const curIdx = curId ? ids.indexOf(curId) : -1;
  const nextIdx = Math.min(Math.max(curIdx + dir, 0), ids.length - 1);
  const targetId = ids[nextIdx];
  if (targetId && targetId !== curId) {
    seekToSentence(rt, targetId);
  }
}

/** This soon after a sentence began, the one before it is meant. */
const JUST_BEGUN_S = 0.8;

export function saySlowly(rt: PlayerRuntime): void {
  const { language, turtle, setTurtle } = useLearningStore.getState();
  const here = useAudioStore.getState().currentSentenceId;
  if (!language || !here || !rt.engine) return;
  const active = rt.gap !== null || isActivePlaybackState(rt.engine.getState());
  let sentenceId = here;
  if (turtle?.sentenceId !== here && active && !rt.gap) {
    const pos = rt.engine.currentPosition();
    const chunk = pos && getChunks().find((c) => c.id === pos.chunkId);
    const s = getSentenceMap().get(here);
    const ids = orderedSentenceIds(getChunks());
    if (pos && chunk && s) {
      const start = offsetForSentenceInChunk(chunk, { id: here, charStart: s.char_start, charEnd: s.char_end }, decodedChunks.get(chunk.id)?.words);
      if (pos.offsetS - start < JUST_BEGUN_S && ids.indexOf(here) > 0) sentenceId = ids[ids.indexOf(here) - 1];
    }
  }
  const again = turtle?.sentenceId === sentenceId;
  setTurtle({ sentenceId, how: again && turtle.how === "slow" ? "slower" : "slow", pauseAfter: again ? turtle.pauseAfter : !active });
  seekToSentence(rt, sentenceId);
}

/** Media Session `seekbackward`/`seekforward` -- moves `deltaS` seconds
 * (negative = backward) from wherever the engine currently is, walking
 * across chunk boundaries as needed. Only walks through chunks whose real
 * decoded duration is already known (`decodedChunks`); hitting an undecoded
 * chunk stops the walk there rather than guessing, since landing a few
 * seconds off within a chunk is harmless but landing in the wrong chunk
 * (from a bad estimate) isn't. A no-op if nothing is primed yet. */
export function seekByOffset(rt: PlayerRuntime, deltaS: number): void {
  const engine = rt.engine;
  if (!engine) return;
  const pos = engine.currentPosition();
  if (!pos) return;
  // `deltaS` is real WALL-CLOCK seconds, while `pos.offsetS` and
  // `decodedChunks`' `durationS` are MEDIA time, unscaled by `playbackRate`
  // (see `MediaElementEngine.ts`: at 2x, `currentTime` advances 2
  // media-seconds per real second). So a "skip 10 real seconds" seek must
  // move `pos.offsetS` by `10 * rate` media-seconds. `walkSeekOffset` has
  // no speed-awareness of its own, which is why the conversion happens here.
  const speed = getDoc()?.speed;
  const rate = speed && speed > 0 ? speed : 1;
  const deltaMediaS = deltaS * rate;
  const chunks = getChunks();
  const ordered = [...chunks].sort((a, b) => a.index - b.index);
  const orderedIds = ordered.filter((c) => !isChunkSkipped(c)).map((c) => c.id);
  // Decoded durations first, then the server-known per-chunk durations
  // (`chunkDurationsS`: base speed = media seconds, indexed by position in
  // the chunk list, null when not synthesized) so a skip isn't stopped by a
  // chunk that merely isn't decoded in this window.
  const serverDurations = useAudioStore.getState().chunkDurationsS;
  const indexById = new Map(chunks.map((c, i) => [c.id, i]));
  const durationOf = (id: string) => {
    const decoded = decodedChunks.get(id)?.durationS;
    if (decoded !== undefined) return decoded;
    const i = indexById.get(id);
    return (i !== undefined ? serverDurations?.[i] : undefined) ?? undefined;
  };
  let result: SeekWalkResult | null;
  if (orderedIds.includes(pos.chunkId)) {
    result = walkSeekOffset(orderedIds, durationOf, pos.chunkId, pos.offsetS, deltaMediaS);
  } else {
    // The place is in a part that isn't read: back counts from the end of
    // what is read before it, forward goes to what is read next.
    const at = ordered.findIndex((c) => c.id === pos.chunkId);
    if (at === -1) return;
    const read = (c: Chunk) => !isChunkSkipped(c);
    if (deltaS < 0) {
      const before = ordered.slice(0, at).filter(read).at(-1);
      result = before ? walkSeekOffset(orderedIds, durationOf, before.id, durationOf(before.id) ?? 0, deltaMediaS) : null;
    } else {
      const next = ordered.slice(at + 1).find(read);
      result = next ? { chunkId: next.id, offsetS: 0 } : null;
      if (!next && nothingReadFrom(pos.chunkId)) useReaderStore.getState().setNotice(NOTHING_READ);
    }
  }
  if (!result) return;
  const targetChunk = chunks.find((c) => c.id === result.chunkId);
  if (!targetChunk) return;
  markMoved(rt);
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "explicitNav" });
  syncChapterForChunk(rt, targetChunk.id, true);
  const wasActive = isActivePlaybackState(engine.getState());
  rt.prefetcher?.resetDeliveryAnchor(targetChunk.id);
  rt.jumpedTo = targetChunk.id;
  rt.lastPlayheadChunk = targetChunk.id;
  engine.seekToChunk(targetChunk.id, result.offsetS);
  rt.prefetcher?.setPlayhead(targetChunk.id);
  // Paused stays paused (like Audible / the phone app). The engine doesn't
  // report a position while paused, so move the playhead in the store
  // ourselves for the clock/seek bar.
  if (!wasActive) useAudioStore.getState().setPlayhead(targetChunk.id, result.offsetS);
}

/** The skip back / forward button, J/L keys and Media Session default:
 * `seekByOffset` by the CURRENT `skip_back_s` / `skip_forward_s` setting
 * (read at call time, so a settings change applies without reopening). */
export function skipByInterval(rt: PlayerRuntime, dir: 1 | -1): void {
  const settings = useReaderStore.getState().settings;
  seekByOffset(rt, dir < 0 ? -skipBackS(settings) : skipForwardS(settings));
}

/** Shift+ArrowLeft/Right (also the sidebar's implicit prev/next). Relative
 * to the chapter that's actually PLAYING (or about to resume, if idle at a
 * restored position) -- never to `currentChapterId`, which is the *browsed*
 * chapter while the user is mid-browse (see `chapterBrowsing.ts`'s
 * `nextChapterIdForNav` docstring). A no-op past either end of the
 * document: playback is untouched and browsing (if any) stays in effect.
 * While paused, nav moves the spot but does not start playback (like the
 * phone and Audible); pass `keepPaused: false` to start playing anyway. */
export function chapterNav(rt: PlayerRuntime, dir: 1 | -1, opts: { keepPaused?: boolean } = {}): void {
  const text = getText();
  if (!text) return;
  let nextId = nextChapterIdForNav(text.chapters, playingChunkChapterId(), dir);
  let firstSentence = nextId ? firstSentenceOf(text, nextId) : undefined;
  while (nextId && !firstSentence) {
    // Only a picture, say: with nothing to play there, the next press would
    // lead to the same chapter again.
    nextId = nextChapterIdForNav(text.chapters, nextId, dir);
    firstSentence = nextId ? firstSentenceOf(text, nextId) : undefined;
  }
  if (!nextId || !firstSentence) return;
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "explicitNav" });
  useReaderStore.getState().setFollowingPlayback(true);
  useReaderStore.getState().setCurrentChapter(nextId);
  seekToSentence(rt, firstSentence.id, undefined, { keepPaused: opts.keepPaused ?? true });
}

/** Where a chapter starts: its first sentence that isn't skipped, or its
 * first one when all of them are. */
function firstSentenceOf(text: DocumentText, chapterId: string): Sentence | undefined {
  const blocks = text.blocks.filter((b) => b.chapter_id === chapterId && b.sentences.length > 0);
  const skip = getSkipState();
  return (blocks.find((b) => !skip || !isBlockSkipped(b, skip.prefs)) ?? blocks[0])?.sentences[0];
}

/** The reader has read up to `sentenceId` without the voice. `end`: that is the
 * end of the book, so play goes on from the place they had before. */
export function readTo(rt: PlayerRuntime, sentenceId: string, end = false): void {
  if (isActivePlaybackState(useAudioStore.getState().playbackState)) return;
  const chunk = chunkForSentence(getChunks(), sentenceId);
  if (!chunk || !rt.engine) return;
  const before = useAudioStore.getState().currentSentenceId;
  markMoved(rt);
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "explicitNav" });
  const sentence = getSentenceMap().get(sentenceId);
  moveSpot(rt, chunk, sentence ? startOfSentence(chunk, sentence) : 0, sentenceId);
  rt.readWithoutVoice = true;
  if (end) rt.playFrom = before;
  persistPositionNow(rt);
}

/** Saves the book's speed, which also changes the playback; says so when that fails. */
export async function changeSpeed(speed: number): Promise<void> {
  const store = useReaderStore.getState();
  try {
    await store.updateSettings({ speed });
  } catch {
    store.setNotice("Couldn't change the speed. Try again.");
  }
}

export async function play(rt: PlayerRuntime): Promise<void> {
  const d = getDoc();
  if (!d) return;
  if (rt.readWithoutVoice) useReaderStore.getState().setFollowingPlayback(true);
  rt.readWithoutVoice = false;
  // Playing again after browsing another chapter takes the reader back to
  // the voice, as it did when the reader showed one chapter at a time.
  if (rt.browsingChapter) {
    useReaderStore.getState().setFollowingPlayback(true);
    useReaderStore.getState().requestRecenter();
  }
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "playFromStopped" });
  if (!d.engine_id || !d.voice_id) {
    const kokoro = useReaderStore.getState().engines.find((e) => e.id === "kokoro");
    const voiceId = kokoro?.default_voice || "af_heart";
    await useReaderStore.getState().updateSettings({ engine_id: "kokoro", voice_id: voiceId, speed: d.speed || 1.0 });
    const fresh = useReaderStore.getState().currentDoc;
    if (fresh) ensurePrefetcherForSettings(rt, fresh);
  }
  const from = rt.playFrom;
  rt.playFrom = null;
  const fromChunk = from && from !== "start" ? chunkForSentence(getChunks(), from) : undefined;
  if (from && fromChunk) {
    const sentence = getSentenceMap().get(from);
    moveSpot(rt, fromChunk, sentence ? startOfSentence(fromChunk, sentence) : 0, from);
  } else if (
    from === null &&
    (rt.engine?.getState() === "ended" ? recordingStopsAt : nothingReadFrom)(useAudioStore.getState().currentChunkId)
  ) {
    // Not "the book is over": that would lose the place.
    useReaderStore.getState().setNotice(NOTHING_READ);
    return;
  } else if (from === "start" || rt.engine?.getState() === "ended") {
    // The book is over: from the start again.
    const start = defaultStartChunk(getChunks(), getBlockMap(), { ...(getSkipPrefs() ?? d), start_sentence_id: d.start_sentence_id });
    if (start) seekToChunkOffset(rt, start.id, 0, d.start_sentence_id && start.sentence_ids.includes(d.start_sentence_id) ? d.start_sentence_id : undefined);
  }
  maybeAutoRewind(rt);
  rt.resume = { kind: "playing" };
  rt.engine?.play();
}

/** Auto-rewind on resume (`autoRewind.ts`): called right before `play()`,
 * while the engine is still paused, so the seek lands silently. Does nothing
 * when the setting is off, playback is already running or finished, the
 * user moved the spot while paused, or the spot is the very start of the
 * book (new session). */
function maybeAutoRewind(rt: PlayerRuntime): void {
  const engine = rt.engine;
  if (!engine || useReaderStore.getState().settings?.auto_rewind === false) return;
  if (isActivePlaybackState(engine.getState()) || engine.getState() === "ended") return;
  const state = rt.resume ?? ({ kind: "new" } as const);
  const wallMs = rewindForResume(state, Date.now());
  if (wallMs <= 0) return;
  const pos = engine.currentPosition();
  const doc = getDoc();
  const prefs = getSkipPrefs();
  if (!pos || !doc || !prefs) return;
  const chunks = getChunks();
  const blockMap = getBlockMap();
  if (state.kind === "new") {
    // A saved position at the very start of the book needs no rewind.
    const start = defaultStartChunk(chunks, blockMap, { ...prefs, start_sentence_id: doc.start_sentence_id });
    if (start && start.id === pos.chunkId && pos.offsetS < 0.5) return;
  }
  const ordered = [...chunks].sort((a, b) => a.index - b.index).filter((c) => !isChunkSkipped(c));
  const orderedIds = ordered.map((c) => c.id);
  const here = chunks.find((c) => c.id === pos.chunkId);
  const chapterId = chapterIdForChunk(here, blockMap);
  const chapterStart = chapterId ? ordered.find((c) => chapterIdForChunk(c, blockMap) === chapterId) : undefined;
  // Wall-clock seconds of listening are `speed` times as many media seconds.
  const rewindS = (wallMs / 1000) * (doc.speed > 0 ? doc.speed : 1);
  const sentenceMap = getSentenceMap();
  const target = applyRewind(pos, rewindS, {
    orderedChunkIds: orderedIds,
    durationS: (id) => decodedChunks.get(id)?.durationS,
    chapterStartChunkId: chapterStart?.id ?? null,
    snap: (spot) => {
      const chunk = chunks.find((c) => c.id === spot.chunkId);
      if (!chunk) return { ...spot, sentenceId: null };
      const snapped = snapToSentenceStart(chunk, decodedChunks.get(chunk.id)?.words, spot.offsetS, sentenceMap);
      return { chunkId: chunk.id, ...snapped };
    },
  });
  if (!target) return;
  const { moves } = rt;
  seekToChunkOffset(rt, target.chunkId, target.offsetS, target.sentenceId ?? undefined);
  rt.moves = moves; // not a place the user chose
}

export function pause(rt: PlayerRuntime): void {
  // Remember when an ACTIVE playback was paused (a pause of an already
  // paused player must not reset the clock, nor undo a cancelled rewind).
  if (rt.engine && (rt.gap || isActivePlaybackState(rt.engine.getState()))) rt.resume = { kind: "paused", at: Date.now() };
  useAudioStore.getState().setPositionOffset(0);
  if (rt.gap) {
    // Between two sentences: the engine already is paused, only quietly.
    rt.gap.cancel();
    rt.gap = null;
    useAudioStore.getState().setPlaybackState("paused");
    rt.mediaSession?.setPlaybackState("paused");
  }
  rt.engine?.pause();
  persistPositionNow(rt);
}

export function toggle(rt: PlayerRuntime): void {
  if (isActivePlaybackState(useAudioStore.getState().playbackState)) {
    pause(rt);
  } else {
    void play(rt);
  }
}

/** Moves the playhead to `offsetS` into `chunkId` WITHOUT changing whether
 * the player is playing (a remote seek while paused must not start audio --
 * unlike `seekToSentence`). Seeds the audio store like the initial prime, so
 * a paused player reports/saves the new spot. */
export function seekToChunkOffset(rt: PlayerRuntime, chunkId: string, offsetS: number, sentenceId?: string): void {
  const chunk = getChunks().find((c) => c.id === chunkId);
  if (!chunk || !rt.engine) return;
  markMoved(rt);
  rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "explicitNav" });
  syncChapterForChunk(rt, chunk.id, true);
  moveSpot(rt, chunk, offsetS, sentenceId);
}

/** The engine, the store and the prefetcher to one spot; what the reader
 * shows is up to the caller. */
function moveSpot(rt: PlayerRuntime, chunk: Chunk, offsetS: number, sentenceId?: string): void {
  if (!rt.engine) return;
  const target = sentenceId ? getSentenceMap().get(sentenceId) : undefined;
  const sentence = sentenceId ?? chunk.sentence_ids[0] ?? useAudioStore.getState().currentSentenceId;
  rt.jumpedTo = chunk.id;
  useAudioStore.getState().setPositionOffset(offsetS);
  useAudioStore.getState().setPosition(chunk.id, sentence, null, offsetS);
  rt.prefetcher?.resetDeliveryAnchor(chunk.id);
  rt.lastPlayheadChunk = chunk.id;
  if (target && offsetS === 0 && target.char_start > chunk.char_start && !decodedChunks.has(chunk.id)) {
    rt.engine.seekToChunk(chunk.id, 0, { resolveOffsetS: () => startOfSentence(chunk, target) });
  } else rt.engine.seekToChunk(chunk.id, offsetS);
  rt.prefetcher?.setPlayhead(chunk.id);
}
