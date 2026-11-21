/** Prefetcher lifecycle and the server-driven audio feeds around it:
 * (re)creating the `Prefetcher` when the document's engine/voice changes,
 * refreshing per-chunk durations, reviving failed chunks when the engine
 * comes back, and the per-document `chunk.ready`/`chunk.failed` SSE. */

import { useEffect } from "react";
import * as api from "../../api/client";
import { docEventsUrl, subscribeToEvents } from "../../api/sse";
import type { ChunkFailedEvent, ChunkReadyEvent, Document } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import type { MediaElementEngine } from "../MediaElementEngine";
import { Prefetcher } from "../Prefetcher";
import {
  firstPlayableChunk,
  getBlockMap,
  getChunks,
  getSkipPrefs,
  isActivePlaybackState,
  isChunkSkipped,
  type PlayerRuntime,
} from "../playerRuntime";
import { chunkForSentence } from "../textIndex";

/** Hands a Prefetcher delivery to the engine.
 *
 * The delivery is tagged with the engine's CURRENT seek generation, not the
 * `payload.generation` the fetch was stamped with when it started. The
 * Prefetcher only ever delivers in document order from the anchor the last
 * seek set (`resetDeliveryAnchor`), so a delivery reaching this point is by
 * construction the next chunk of the timeline the engine is building NOW --
 * whatever generation its fetch began in. Passing the fetch-time generation
 * made the engine drop every chunk whose fetch was still in flight when a
 * seek (a word click, a chapter jump, a recovery) bumped the generation, except
 * the seek target itself: the Prefetcher had already marked those chunks
 * delivered and never sent them again, so playback ran to the end of the
 * target chunk and then sat in "buffering" forever, with the next chunk's
 * audio sitting ready in the decoded cache. */
export function deliverToEngine(
  engine: Pick<MediaElementEngine, "appendChunk" | "getGeneration">,
  chunkId: string,
  gapBeforeMs: number,
  payload: { buffer: ArrayBuffer },
): void {
  engine.appendChunk({ id: chunkId }, payload.buffer, gapBeforeMs, engine.getGeneration());
}

/** (Re)creates the Prefetcher for `d`'s current (engine, voice) settings.
 * Idempotent -- a no-op if that key hasn't actually changed.
 *
 * The key deliberately omits `speed`: `api.audioUrl` always requests
 * `PLAYBACK_AUDIO_SPEED` regardless of the document's configured speed, and
 * speed is applied as `element.playbackRate`, so a pure speed change
 * returns here before touching the Prefetcher or the engine.
 *
 * On an actual engine/voice switch mid-doc, resumes at the same chunk
 * (chunking is engine-independent) from its start -- the exact
 * same-sentence offset isn't knowable until the new engine's word timings
 * arrive, so this is a coarse (chunk-granularity, usually 1-3 sentences)
 * approximation of "resume at the same sentence". */
export function ensurePrefetcherForSettings(rt: PlayerRuntime, d: Document): void {
  if (!d.engine_id || !d.voice_id) return;
  const key = `${d.engine_id}|${d.voice_id}`;
  if (key === rt.lastSettingsKey) return;
  const isFirstForDoc = rt.lastSettingsKey === null;
  rt.lastSettingsKey = key;

  const previousPosition = rt.engine?.currentPosition() ?? null;

  rt.prefetcher?.destroy();
  const settingsKey = { e: d.engine_id, v: d.voice_id, s: api.formatSpeed(d.speed) };
  useAudioStore.getState().setSettingsKey(settingsKey);
  // `setSettingsKey` always forces `playbackState` to "buffering" -- correct
  // for a *live* engine/voice switch, but wrong for the very first settings
  // assignment on a freshly opened document: that's just priming, and a
  // stray "buffering" would make `toggle()` treat the first Play click as a
  // *pause*. Only a real switch (isFirstForDoc === false) should show it.
  if (isFirstForDoc) {
    useAudioStore.getState().setPlaybackState("idle");
  }

  let startChunkId = firstPlayableChunk(getChunks(), getBlockMap(), getSkipPrefs() ?? d)?.id;
  if (isFirstForDoc && d.position_sentence_id) {
    const savedChunk = chunkForSentence(getChunks(), d.position_sentence_id);
    if (savedChunk) startChunkId = savedChunk.id;
  }
  if (!isFirstForDoc && previousPosition) {
    startChunkId = previousPosition.chunkId;
    rt.lastPlayheadChunk = null;
    // A genuine engine/voice switch always restarts this chunk from its
    // beginning -- see the docstring above.
    rt.engine?.seekToChunk(startChunkId, 0, { force: true });
  }

  if (!startChunkId) return;

  const prefetcher = new Prefetcher({
    docId: d.id,
    settings: settingsKey,
    chunks: getChunks(),
    isChunkSkipped,
    audioUrl: api.audioUrl,
    startChunkId,
    onDecoded: (chunkId, payload) => {
      decodedChunks.set(chunkId, {
        buffer: payload.buffer,
        words: payload.words,
        timingSource: payload.timingSource,
        durationS: payload.durationS,
      });
      useAudioStore.getState().markChunkStatus(chunkId, payload.degraded ? "degraded" : "ready");
      // Content is cached above regardless -- still useful on a future seek
      // back onto this chunk. Only the *append* is generation-gated:
      // `appendChunk()` itself drops it if stale and it isn't what's
      // currently wanted (see `MediaElementEngine`'s "Seek generations").
      const chunk = getChunks().find((c) => c.id === chunkId);
      if (rt.engine) deliverToEngine(rt.engine, chunkId, chunk?.gap_before_ms ?? 0, payload);
    },
    onFailed: (chunkId, error) => {
      useAudioStore.getState().markChunkStatus(chunkId, "failed", error);
    },
    postPriority: api.postSynthesisPriority,
    getGeneration: () => rt.engine?.getGeneration() ?? 0,
    // Only fetch/request synthesis while playback is active -- opening a
    // document (or switching its voice while paused) must not start the
    // GPU. `usePlaybackEngine` arms/disarms from here on.
    armed: isActivePlaybackState(useAudioStore.getState().playbackState),
  });
  rt.prefetcher = prefetcher;
  // Re-point the shared cache's eviction callback at the Prefetcher that's
  // actually live now -- required to un-stall a seek back onto an evicted
  // chunk (see `DecodedChunkCache`/`Prefetcher.onEvicted`).
  decodedChunks.setOnEvict((chunkId) => rt.prefetcher?.onEvicted(chunkId));
  prefetcher.setPlayhead(startChunkId);
}

/** Trailing debounce for SSE-driven duration refetches: a burst of
 * chunk.ready/chunk.failed events collapses into one request. */
export const DURATIONS_REFRESH_DEBOUNCE_MS = 500;

/** Monotonic id of the latest durations request; a response is applied only
 * if it is still the newest one AND its document is still the current one,
 * so a slow older response can never clobber a newer one. */
let durationsRequestSeq = 0;
let durationsTimer: ReturnType<typeof setTimeout> | null = null;

export function refreshChunkDurations(doc: Document): void {
  if (!doc.engine_id || !doc.voice_id) return;
  const seq = ++durationsRequestSeq;
  void api
    .getChunkDurations(doc.id, doc.engine_id, doc.voice_id)
    .then((res) => {
      if (seq !== durationsRequestSeq) return;
      const cur = useReaderStore.getState().currentDoc;
      if (!cur || cur.id !== doc.id) return;
      useAudioStore.getState().setChunkDurations(res.durations);
    })
    .catch(() => {
      // Silently ignore errors on fetching durations
    });
}

/** Debounced (trailing) `refreshChunkDurations`. */
export function scheduleChunkDurationsRefresh(doc: Document): void {
  if (durationsTimer) clearTimeout(durationsTimer);
  durationsTimer = setTimeout(() => {
    durationsTimer = null;
    refreshChunkDurations(doc);
  }, DURATIONS_REFRESH_DEBOUNCE_MS);
}

export function cancelChunkDurationsRefresh(): void {
  if (durationsTimer) clearTimeout(durationsTimer);
  durationsTimer = null;
}

export function usePrefetch(rt: PlayerRuntime): void {
  const doc = useReaderStore((s) => s.currentDoc);
  const activeEngineAvailability = useReaderStore(
    (s) => s.engines.find((e) => e.id === s.currentDoc?.engine_id)?.availability ?? null,
  );

  // Fetch chunk durations when engine/voice changes.
  useEffect(() => {
    if (doc) refreshChunkDurations(doc);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id, doc?.engine_id, doc?.voice_id]);

  // Retry chunks the Prefetcher gave up on (410) once the doc's active
  // engine is reachable again -- a 410 is not permanent (the API re-queues
  // such chunks the moment EngineManager reports the engine reachable).
  // `engines` is kept live by the app's global `engine.status` SSE.
  useEffect(() => {
    if (!activeEngineAvailability) return;
    if (activeEngineAvailability !== "unreachable" && activeEngineAvailability !== "error") {
      rt.prefetcher?.retryFailed();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeEngineAvailability]);

  // Per-doc SSE: chunk.ready / chunk.failed (one event per chunk). Also
  // refresh durations on chunk.ready/failed, debounced to avoid hammering the API.
  useEffect(() => {
    if (!doc) return;
    const sub = subscribeToEvents(docEventsUrl(doc.id), {
      "chunk.ready": (evt: ChunkReadyEvent) => {
        useAudioStore.getState().markChunkStatus(evt.chunk_id, evt.degraded ? "degraded" : "ready");
        rt.prefetcher?.onChunkReadyEvent(evt.chunk_id);
        // A chunk landing ready is a sign the engine is producing audio
        // again in general -- revive anything else the Prefetcher had given
        // up on too, rather than waiting out each one's own backoff timer.
        rt.prefetcher?.retryFailed();
        scheduleChunkDurationsRefresh(doc);
      },
      "chunk.failed": (evt: ChunkFailedEvent) => {
        useAudioStore.getState().markChunkStatus(evt.chunk_id, "failed", evt.error);
        // A failed chunk's audio may have been removed; resync the layer.
        scheduleChunkDurationsRefresh(doc);
      },
    });
    return () => {
      sub.close();
      cancelChunkDurationsRefresh();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id, doc?.engine_id, doc?.voice_id]);
}
