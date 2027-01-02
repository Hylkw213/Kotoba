/** Saving the reading position (every 5 s while playing, on pause, on
 * unload, on leaving a document) and re-syncing it -- from the server when a
 * paused tab regains focus or the events connection is back, from the
 * `doc.position` event when the phone pushes one for the open document. */

import { useEffect } from "react";
import * as api from "../../api/client";
import { globalEventsUrl, subscribeToEvents } from "../../api/sse";
import type { Block, Chunk, DocPositionEvent, Document, PositionUpdate } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { forgetOwnPositionWrites, useReaderStore, withHeardPlace } from "../../store/reader";
import { risingNow } from "../../lib/risingNow";
import { nextBrowsingState } from "../chapterBrowsing";
import { syncChapterForChunk } from "../chapterSync";
import { getBlockMap, getChunks, getDoc, getSentenceMap, getSkipPrefs, isActivePlaybackState, type PlayerRuntime, type SavedPlace } from "../playerRuntime";
import { anchorSentence, chunkForSentence, hasPlayableAfter, offsetForSentenceInChunk, type SkipPrefs } from "../textIndex";

export const POSITION_SAVE_INTERVAL_MS = 5000;

/** Nobody touched this window for this long: they aren't reading here. */
const AWAY_MS = 30_000;
let touchedAt = -Infinity;

/** Notes when this window is touched, until the returned function is called. */
export function watchTouches(): () => void {
  const touched = () => void (touchedAt = Date.now());
  const events = ["wheel", "pointerdown", "keydown"] as const;
  for (const e of events) window.addEventListener(e, touched, { passive: true, capture: true });
  return () => {
    for (const e of events) window.removeEventListener(e, touched, { capture: true });
  };
}

/** How far the engine may be from the settled place and still be there. */
const SETTLED_S = 0.05;

/** The api has this place: nothing to save until the player leaves it. */
export function settleAt(rt: PlayerRuntime, docId: string, at: { chunkId: string; offsetS: number }): void {
  rt.settled = { docId, chunkId: at.chunkId, offsetS: at.offsetS, moves: rt.moves };
}

/** Whether the player still is where the api knows it to be. Saving that
 * again would make this computer look like the last one read on, and the
 * phone would drop what was read on it meanwhile. */
function isSettled(rt: PlayerRuntime, docId: string, sentenceId: string, chunks: Chunk[]): boolean {
  const { saved } = rt.settled ?? {};
  return isAt(rt, docId, rt.settled) && (!saved || !comesAfter(chunks, sentenceId, saved.sentenceId));
}

/** Whether sentence `a` comes later in the book than `b`. The highlight that
 * catches up with the voice only goes on; it goes back when the audio of a
 * place picked before it was loaded comes in, which says nothing. */
function comesAfter(chunks: Chunk[], a: string, b: string): boolean {
  const [ca, cb] = [chunkForSentence(chunks, a), chunkForSentence(chunks, b)];
  if (!ca || !cb) return false;
  return ca.id === cb.id ? ca.sentence_ids.indexOf(a) > cb.sentence_ids.indexOf(b) : ca.index > cb.index;
}

function isAt(rt: PlayerRuntime, docId: string, at: SavedPlace | null): boolean {
  const pos = rt.engine?.currentPosition();
  return (
    !!at &&
    !!pos &&
    at.docId === docId &&
    at.moves === rt.moves &&
    at.chunkId === pos.chunkId &&
    Math.abs(at.offsetS - pos.offsetS) < SETTLED_S
  );
}

function isSameSpot(pos: PositionUpdate, spot: { sentenceId: string; offsetS: number }): boolean {
  return pos.position_sentence_id === spot.sentenceId && Math.abs((pos.position_offset_s ?? 0) - spot.offsetS) <= 1e-3;
}

/** What a place is named by. */
interface BookParts {
  chunks: Chunk[];
  blocks: Map<string, Block>;
  prefs: SkipPrefs | null;
}

const openParts = (): BookParts => ({ chunks: getChunks(), blocks: getBlockMap(), prefs: getSkipPrefs() });

/** Saves the engine's position to the document that position is IN --
 * `docId` (the id the calling effect captured) or, for the live callers
 * (`pause()`), whatever document is open now.
 *
 * Addressing the write by id is the whole point: this also runs from an
 * effect cleanup and from unmount, both of which fire *after*
 * `openDocument` has already switched the store to the next document, so
 * routing the write through `currentDocId` stamped the document being
 * *left* onto the document being *opened* (see `store/reader.ts`'s
 * `updateDocumentPositionById` docstring).
 *
 * The `audio.docId` check is the same guard from the other side: the
 * sentence id comes from the audio store, which is re-initialised per
 * document (`initForDoc`), so a mismatch means the engine and the sentence
 * describe different books and there is nothing truthful to save.
 *
 * `parts`: the book's, for a save as it closes: the store has let go of them
 * by then. */
export function persistPositionNow(
  rt: PlayerRuntime,
  docId?: string,
  opts?: { keepalive?: boolean },
  parts: BookParts = openParts(),
): void {
  const targetId = docId ?? getDoc()?.id;
  if (!targetId) return;
  const spot = currentSpot(rt, targetId, { anchored: true }, parts);
  if (!spot) return;
  // Not again, unless the page goes away with the first request under way.
  const underWay = !!opts?.keepalive && !!rt.sending && rt.sending === rt.settled;
  if (isSettled(rt, targetId, spot.sentenceId, parts.chunks) && !underWay) return;
  const now = risingNow();
  // The same place, only named better now or sent again: as old as before.
  const savedSince = isAt(rt, targetId, rt.settled) ? rt.settled?.saved?.at : undefined;
  // Picked a while ago without playing from it: that is when they were there.
  const moved = rt.movedAt !== null && now - rt.movedAt > 1000 ? rt.movedAt : now;
  const since = isAt(rt, targetId, rt.unsaved) ? rt.unsaved!.at : (savedSince ?? moved);
  rt.unsaved = null;
  const pos = rt.engine?.currentPosition();
  if (pos) settleAt(rt, targetId, pos);
  const saving = rt.settled;
  if (saving) saving.saved = { ...spot, at: since };
  rt.sending = saving;
  Promise.resolve(
    useReaderStore.getState().updateDocumentPositionById(
      targetId,
      {
        position_sentence_id: spot.sentenceId,
        position_offset_s: spot.offsetS,
        at_ms: since,
        ...(since < now ? { age_s: (now - since) / 1000 } : {}),
      },
      opts,
    ),
  ).then(
    (kept) => {
      if (rt.sending === saving) rt.sending = null;
      // Sent late, the api can have kept a newer place: go there. Not to the
      // one just sent: that can say less than where the player is.
      return since < now && kept && !isSameSpot(kept, spot) ? resyncPositionFromServer(rt) : undefined;
    },
    (err: unknown) => {
      if (rt.sending === saving) rt.sending = null;
      if (saving && rt.settled === saving) {
        rt.settled = null; // not saved: the next one tries again
        rt.unsaved = { ...saving, at: since };
      }
      throw err;
    },
  );
}

/** The (sentence id, offset) pair the player would save for `docId` right
 * now -- also what the Connect reporter sends as `sentence_id`/`offset_s`.
 * Null when the engine/sentence don't describe `docId` yet.
 *
 * `offsetS` is an offset INTO THE SAVED SENTENCE'S CHUNK -- that's how it's
 * read back. The engine's offset is into whatever chunk the engine is on,
 * and at a chunk boundary the (2 Hz) sentence and the (live) engine chunk
 * can be one chunk apart -- pairing those two numbers would restore a spot
 * that never existed. The offset is used only while they agree.
 *
 * The `audio.docId` check guards the other side: the sentence id comes from
 * the audio store, which is re-initialised per document (`initForDoc`), so
 * a mismatch means the engine and the sentence describe different books and
 * there is nothing truthful to save.
 *
 * A place in the rest of a sentence split over chunks is named by the next
 * sentence that begins there; not with `anchored` false: the one being read. */
export function currentSpot(
  rt: PlayerRuntime,
  docId: string,
  opts: { anchored: boolean } = { anchored: true },
  { chunks, blocks, prefs }: BookParts = openParts(),
): { sentenceId: string; offsetS: number } | null {
  if (!rt.engine) return null;
  const audio = useAudioStore.getState();
  if (audio.docId !== docId) return null;
  const pos = rt.engine.currentPosition();
  const sentenceId = audio.currentSentenceId;
  if (!pos || !sentenceId) return null;
  const sentenceChunk = chunkForSentence(chunks, sentenceId);
  if (sentenceChunk?.id === pos.chunkId) return { sentenceId, offsetS: pos.offsetS };
  if (!opts.anchored) return { sentenceId, offsetS: 0 };
  // The rest of a sentence that began in the chunk before.
  const chunk = chunks.find((c) => c.id === pos.chunkId);
  let anchor = chunk ? anchorSentence(chunks, chunk, sentenceId) : sentenceId;
  // Not by the last sentence of the book: the api takes that for its end.
  if (chunk && anchor === chunk.sentence_ids[chunk.sentence_ids.length - 1]) {
    if (!prefs || !hasPlayableAfter(chunks, blocks, prefs, chunk.id)) anchor = sentenceId;
  }
  // 0 would mean the start of that sentence, further on.
  if (anchor !== sentenceId) return { sentenceId: anchor, offsetS: Math.max(pos.offsetS, 0.001) };
  return { sentenceId, offsetS: 0 };
}

/** Re-primes the engine at a saved position -- `position_offset_s` is an
 * offset INTO THE SAVED SENTENCE'S CHUNK (the phone always sends the
 * chunk's first sentence plus its within-chunk offset), so it is used as-is
 * when > 0; only 0/null (the web saves 0 when its sentence and engine chunk
 * disagree) falls back to the sentence's own start. Seeds the audio store
 * too so the highlight/seek bar -- and any save before the Highlighter can
 * name a sentence -- reflect the new spot. WITHOUT starting playback; a
 * no-op while actively playing, or when the text/chunks aren't loaded. */
export function applyPositionToRuntime(
  rt: PlayerRuntime,
  pos: PositionUpdate,
): void {
  if (!pos.position_sentence_id || !rt.engine) return;
  if (isActivePlaybackState(useAudioStore.getState().playbackState)) return;
  const chunk = chunkForSentence(getChunks(), pos.position_sentence_id);
  if (!chunk) return;
  let offset = pos.position_offset_s ?? 0;
  if (!(offset > 0)) {
    const sentence = getSentenceMap().get(pos.position_sentence_id);
    offset = sentence
      ? offsetForSentenceInChunk(
          chunk,
          { id: pos.position_sentence_id, charStart: sentence.char_start, charEnd: sentence.char_end },
          decodedChunks.get(chunk.id)?.words,
        )
      : 0;
  }
  const cur = rt.engine.currentPosition();
  const docId = getDoc()?.id;
  if (cur && cur.chunkId === chunk.id && Math.abs(cur.offsetS - offset) < 0.5) {
    if (docId) settleAt(rt, docId, cur);
    return; // already there
  }
  rt.settled = null; // nothing to save halfway
  rt.jumpedTo = chunk.id;
  useAudioStore.getState().setPositionOffset(offset);
  useAudioStore.getState().setPosition(chunk.id, pos.position_sentence_id, null, offset);
  rt.playFrom = null;
  if (rt.resume?.kind !== "playing") rt.resume = { kind: "moved" }; // the spot changed: no rewind
  rt.prefetcher?.resetDeliveryAnchor(chunk.id);
  rt.lastPlayheadChunk = chunk.id;
  rt.engine.seekToChunk(chunk.id, offset);
  if (docId) settleAt(rt, docId, { chunkId: chunk.id, offsetS: offset });
  // Scrolled away before they went on elsewhere: show where they are now.
  if (Date.now() - touchedAt > AWAY_MS) {
    rt.browsingChapter = nextBrowsingState(rt.browsingChapter, { type: "explicitNav" });
    useReaderStore.getState().setFollowingPlayback(true);
  }
  rt.prefetcher?.setPlayhead(chunk.id);
  syncChapterForChunk(rt, chunk.id);
}

/** Re-fetches this doc's saved position from the server and, if it differs
 * from wherever the engine currently is, re-primes the seek target --
 * WITHOUT starting playback. Paired with the cross-tab lock: when another
 * tab plays (and thereby pauses THIS tab), that tab's own position saves
 * are the only record of how far it got. A no-op while this tab is itself
 * actively playing -- re-checked after the await in case playback started
 * while the fetch was in flight. */
export async function resyncPositionFromServer(rt: PlayerRuntime): Promise<void> {
  const d = getDoc();
  if (!d || !rt.engine) return;
  if (isActivePlaybackState(useAudioStore.getState().playbackState)) return;
  const { moves } = rt;
  if (rt.settled?.docId !== d.id || rt.settled.moves !== moves) {
    // The user moved and the api doesn't know (that save failed, as the api
    // was away): tell it, instead of taking them back.
    persistPositionNow(rt, d.id);
    return;
  }
  // Its own save is still under way: nothing there is newer.
  if (rt.sending && rt.sending === rt.settled) return;
  const { settled } = rt;
  let fresh: Document;
  try {
    fresh = await api.getDocument(d.id);
  } catch {
    return; // network hiccup -- the next visibilitychange retries
  }
  if (getDoc()?.id !== d.id) return; // doc switched while awaiting
  if (rt.moves !== moves || rt.settled !== settled) return; // picked, saved or came from the phone while awaiting
  forgetOwnPositionWrites(d.id);
  const place = withHeardPlace(fresh);
  // Its own save: that can say less than where the player is.
  if (settled?.saved && isSameSpot(place, settled.saved)) return;
  applyPositionToRuntime(rt, place);
}

/** A `doc.position` event for the open document (the phone pushed its
 * position): re-prime the paused engine there, no extra GET. Ignored for
 * another document, or while the doc's chunks aren't loaded. The echo of this
 * client's own save doesn't get here (`onDocPosition`): applying it could jump
 * the playhead, e.g. a pause at a chunk boundary saves offset 0. */
export function applyRemotePosition(rt: PlayerRuntime, evt: DocPositionEvent): void {
  if (getDoc()?.id !== evt.doc_id || !rt.engine) return;
  if (useAudioStore.getState().docId !== evt.doc_id) return;
  applyPositionToRuntime(rt, evt);
}

/** Saves the place when the voice reaches the end: the saves every few
 * seconds stop there, and the last one can be sentences before it. */
export function saveAtEnd(rt: PlayerRuntime, docId: string): () => void {
  return useAudioStore.subscribe((s, prev) => {
    if (s.playbackState === "ended" && prev.playbackState !== "ended") persistPositionNow(rt, docId);
  });
}

/** Stopped just as the voice began another sentence, the place was saved by the
 * one before: saved again once the highlight is there. */
export function saveWhenCaughtUp(rt: PlayerRuntime, docId: string): () => void {
  return useAudioStore.subscribe((s, prev) => {
    if (s.currentSentenceId === prev.currentSentenceId || isActivePlaybackState(s.playbackState)) return;
    if (rt.settled?.saved && isAt(rt, docId, rt.settled)) persistPositionNow(rt, docId);
  });
}

/** Once the voice reads, they are at the place now, not when they picked it. */
export function forgetMoveOnPlay(rt: PlayerRuntime): () => void {
  return useAudioStore.subscribe((s) => {
    if (isActivePlaybackState(s.playbackState)) rt.movedAt = null;
  });
}

export function usePositionPersistence(rt: PlayerRuntime): void {
  const docId = useReaderStore((s) => s.currentDoc?.id);

  // Every save names `id` explicitly (the document this effect was set up
  // for), never "the open document": the cleanup and a late interval tick
  // both run after the store has moved on to the next document. `save` is
  // its own wrapper because `beforeunload` would otherwise hand
  // `persistPositionNow` the Event as its `docId`.
  useEffect(() => {
    const id = docId;
    if (!id) return;
    let parts = openParts();
    const forget = useReaderStore.subscribe((s) => {
      if (s.currentDoc?.id === id && s.chunks.length > 0) parts = openParts();
    });
    const save = () => persistPositionNow(rt, id, undefined, parts);
    // A plain `fetch()` started from `beforeunload` is routinely cancelled
    // as the page goes away -- precisely the save that matters most.
    // `keepalive` makes the browser finish it after the document is gone.
    const saveOnUnload = () => persistPositionNow(rt, id, { keepalive: true }, parts);
    const interval = setInterval(() => {
      if (useAudioStore.getState().playbackState === "playing") save();
    }, POSITION_SAVE_INTERVAL_MS);
    window.addEventListener("beforeunload", saveOnUnload);
    return () => {
      clearInterval(interval);
      forget();
      window.removeEventListener("beforeunload", saveOnUnload);
      save();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId]);

  useEffect(watchTouches, []);

  useEffect(() => forgetMoveOnPlay(rt), [rt]);

  useEffect(() => (docId ? saveWhenCaughtUp(rt, docId) : undefined), [rt, docId]);

  useEffect(() => (docId ? saveAtEnd(rt, docId) : undefined), [rt, docId]);

  // The phone moved this document's position: follow it while paused.
  useEffect(() => {
    if (!docId) return;
    return useReaderStore.subscribe((state, prev) => {
      const evt = state.lastDocPositionEvent;
      if (evt && evt !== prev.lastDocPositionEvent) applyRemotePosition(rt, evt);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId]);

  // What the phone sent while the events connection was down is lost: ask.
  useEffect(() => {
    if (!docId || typeof EventSource === "undefined") return;
    const sub = subscribeToEvents(globalEventsUrl(), {}, undefined, () => void resyncPositionFromServer(rt));
    return () => sub.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId]);

  // Cross-tab position resync: a paused tab regaining focus picks up
  // wherever the doc's position was last saved (e.g. by another tab that
  // played and paused it since).
  useEffect(() => {
    if (!docId) return;
    function onVisibilityChange(): void {
      if (document.visibilityState === "visible") void resyncPositionFromServer(rt);
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId]);
}
