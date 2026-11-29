/** Saving the reading position (every 5 s while playing, on pause, on
 * unload, on leaving a document) and re-syncing it -- from the server when a
 * paused tab regains focus, from the `doc.position` event when the phone
 * pushes one for the open document. */

import { useEffect } from "react";
import * as api from "../../api/client";
import type { Document, DocPositionEvent } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { isOwnPositionWrite, useReaderStore } from "../../store/reader";
import { syncChapterForChunk } from "../chapterSync";
import { getChunks, getDoc, getSentenceMap, isActivePlaybackState, type PlayerRuntime } from "../playerRuntime";
import { chunkForSentence, offsetForSentenceInChunk } from "../textIndex";

export const POSITION_SAVE_INTERVAL_MS = 5000;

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
 * describe different books and there is nothing truthful to save. */
export function persistPositionNow(
  rt: PlayerRuntime,
  docId?: string,
  opts?: { keepalive?: boolean },
): void {
  const targetId = docId ?? getDoc()?.id;
  if (!targetId) return;
  const spot = currentSpot(rt, targetId);
  if (!spot) return;
  void useReaderStore.getState().updateDocumentPositionById(
    targetId,
    { position_sentence_id: spot.sentenceId, position_offset_s: spot.offsetS },
    opts,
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
 * there is nothing truthful to save. */
export function currentSpot(
  rt: PlayerRuntime,
  docId: string,
): { sentenceId: string; offsetS: number } | null {
  if (!rt.engine) return null;
  const audio = useAudioStore.getState();
  if (audio.docId !== docId) return null;
  const pos = rt.engine.currentPosition();
  const sentenceId = audio.currentSentenceId;
  if (!pos || !sentenceId) return null;
  const sentenceChunk = chunkForSentence(getChunks(), sentenceId);
  const offsetS = sentenceChunk && sentenceChunk.id === pos.chunkId ? pos.offsetS : 0;
  return { sentenceId, offsetS };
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
  pos: { position_sentence_id: string | null; position_offset_s: number | null },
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
  if (cur && cur.chunkId === chunk.id && Math.abs(cur.offsetS - offset) < 0.5) return; // already there
  useAudioStore.getState().setPosition(chunk.id, pos.position_sentence_id, null, offset);
  useAudioStore.getState().setPositionOffset(offset);
  if (rt.resume?.kind !== "playing") rt.resume = { kind: "moved" }; // the spot changed: no rewind
  rt.prefetcher?.resetDeliveryAnchor(chunk.id);
  rt.lastPlayheadChunk = chunk.id;
  rt.engine.seekToChunk(chunk.id, offset);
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
  let fresh: Document;
  try {
    fresh = await api.getDocument(d.id);
  } catch {
    return; // network hiccup -- the next visibilitychange retries
  }
  if (getDoc()?.id !== d.id) return; // doc switched while awaiting
  applyPositionToRuntime(rt, fresh);
}

/** A `doc.position` event for the open document (the phone pushed its
 * position): re-prime the paused engine there, no extra GET. Ignored when it
 * is the echo of this client's own save (`isOwnPositionWrite` -- applying it
 * could jump the playhead, e.g. a pause at a chunk boundary saves offset 0),
 * for another document, or while the doc's chunks aren't loaded. */
export function applyRemotePosition(rt: PlayerRuntime, evt: DocPositionEvent): void {
  if (getDoc()?.id !== evt.doc_id || !rt.engine) return;
  if (useAudioStore.getState().docId !== evt.doc_id) return;
  if (isOwnPositionWrite(evt.doc_id, evt.position_sentence_id, evt.position_offset_s)) return;
  applyPositionToRuntime(rt, evt);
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
    const save = () => persistPositionNow(rt, id);
    // A plain `fetch()` started from `beforeunload` is routinely cancelled
    // as the page goes away -- precisely the save that matters most.
    // `keepalive` makes the browser finish it after the document is gone.
    const saveOnUnload = () => persistPositionNow(rt, id, { keepalive: true });
    const interval = setInterval(() => {
      if (useAudioStore.getState().playbackState === "playing") save();
    }, POSITION_SAVE_INTERVAL_MS);
    window.addEventListener("beforeunload", saveOnUnload);
    return () => {
      clearInterval(interval);
      window.removeEventListener("beforeunload", saveOnUnload);
      save();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId]);

  // The phone moved this document's position: follow it while paused.
  useEffect(() => {
    if (!docId) return;
    return useReaderStore.subscribe((state, prev) => {
      const evt = state.lastDocPositionEvent;
      if (evt && evt !== prev.lastDocPositionEvent) applyRemotePosition(rt, evt);
    });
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
