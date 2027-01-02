/** Prefetcher lifecycle and the server-driven audio feeds around it:
 * (re)creating the `Prefetcher` when the document's engine/voice changes,
 * refreshing per-chunk durations, reviving failed chunks when the engine
 * comes back, and the per-document `chunk.ready`/`chunk.failed` SSE. */

import { useEffect } from "react";
import * as api from "../../api/client";
import { docEventsUrl, subscribeToEvents } from "../../api/sse";
import type { ChunkFailedEvent, ChunkReadyEvent, Document } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { RECORDING } from "../../lib/recording";
import { useReaderStore } from "../../store/reader";
import type { MediaElementEngine } from "../MediaElementEngine";
import { handOverCachedAfter } from "../needChunk";
import { Prefetcher } from "../Prefetcher";
import {
  defaultStartChunk,
  getBlockMap,
  getChunks,
  getSentenceMap,
  getSkipPrefs,
  isActivePlaybackState,
  isChunkSkipped,
  nextPlayableChunkId,
  type PlayerRuntime,
} from "../playerRuntime";
import { chunkForSentence, offsetForSentenceInChunk } from "../textIndex";

/** Hands a Prefetcher delivery to the engine, tagged with `payload.generation`.
 *
 * That is the generation the Prefetcher's delivery anchor was set in (the
 * last seek/re-anchor), stamped at delivery time -- NOT the generation the
 * fetch started in. Tagging with the fetch-time generation made the engine
 * drop every chunk whose fetch was in flight across a seek (the Prefetcher
 * had already marked them delivered, so playback stalled at the next
 * chunk); tagging with `engine.getGeneration()` (c210f16's workaround)
 * fixed that but disabled the engine's stale-delivery guard entirely, so a
 * delivery straddling a voice/settings change could be appended into the
 * new timeline. Anchor-time stamping gets both: in-flight fetches survive a
 * re-anchored seek, while a delivery after the generation moved on without
 * a re-anchor is dropped by `appendChunk`. */
export function deliverToEngine(
  engine: Pick<MediaElementEngine, "appendChunk">,
  chunkId: string,
  gapBeforeMs: number,
  payload: { buffer: ArrayBuffer; generation: number },
): void {
  engine.appendChunk({ id: chunkId }, payload.buffer, gapBeforeMs, payload.generation);
}

/** Where `sentenceId` starts in `chunkId`'s decoded audio; 0 (the start of
 * the chunk) when that can't be told: no word timings, another chunk's
 * sentence. */
function sentenceOffsetS(chunkId: string, sentenceId: string | null): number {
  const chunk = getChunks().find((c) => c.id === chunkId);
  const sentence = sentenceId ? getSentenceMap().get(sentenceId) : undefined;
  if (!chunk || !sentence || !chunk.sentence_ids.includes(sentence.id)) return 0;
  // A chunk's first sentence starts with the chunk, not at its first word.
  if (sentence.char_start <= chunk.char_start) return 0;
  return offsetForSentenceInChunk(
    chunk,
    { id: sentence.id, charStart: sentence.char_start, charEnd: sentence.char_end },
    decodedChunks.get(chunkId)?.words,
  );
}

/** (Re)creates the Prefetcher for `d`'s current (engine, voice) settings.
 * Idempotent -- a no-op if that key hasn't actually changed.
 *
 * The key deliberately omits `speed`: `api.audioUrl` always requests
 * `PLAYBACK_AUDIO_SPEED` regardless of the document's configured speed, and
 * speed is applied as `element.playbackRate`, so a pure speed change
 * returns here before touching the Prefetcher or the engine.
 *
 * On an actual engine/voice switch mid-doc, continues in the same chunk
 * (chunking is engine-independent) at the start of the sentence that was
 * being spoken. Its offset isn't known until the new voice's word timings
 * arrive with the audio, so the engine asks for it then
 * (`resolveOffsetS`), before making a sound. */
export function ensurePrefetcherForSettings(rt: PlayerRuntime, d: Document): void {
  if (!d.engine_id || !d.voice_id) return;
  const key = `${d.engine_id}|${d.voice_id}`;
  if (key === rt.lastSettingsKey) return;
  const isFirstForDoc = rt.lastSettingsKey === null;
  rt.lastSettingsKey = key;

  const previousPosition = rt.engine?.currentPosition() ?? null;
  const spokenSentenceId = useAudioStore.getState().currentSentenceId;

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

  let startChunkId = defaultStartChunk(getChunks(), getBlockMap(), { ...(getSkipPrefs() ?? d), start_sentence_id: d.start_sentence_id })?.id;
  if (isFirstForDoc && d.position_sentence_id) {
    const savedChunk = chunkForSentence(getChunks(), d.position_sentence_id);
    if (savedChunk) startChunkId = savedChunk.id;
  }
  if (!isFirstForDoc && previousPosition) {
    startChunkId = previousPosition.chunkId;
    const chunkId = previousPosition.chunkId;
    rt.lastPlayheadChunk = null;
    rt.engine?.seekToChunk(chunkId, previousPosition.offsetS, {
      force: true,
      resolveOffsetS: () => sentenceOffsetS(chunkId, spokenSentenceId),
    });
  }

  if (!startChunkId) return;

  const prefetcher = new Prefetcher({
    docId: d.id,
    settings: settingsKey,
    // Read live: a book opened early gets the rest of its chunks later.
    get chunks() {
      return getChunks();
    },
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
      const engine = rt.engine;
      if (!engine) return;
      deliverToEngine(engine, chunkId, chunk?.gap_before_ms ?? 0, payload);
      if (payload.generation !== engine.getGeneration()) return;
      const buffered = new Set(engine.getBufferedChunkIds());
      handOverCachedAfter(chunkId, {
        getCached: (id) => decodedChunks.get(id),
        schedule: (id, cached) => {
          const gap = getChunks().find((c) => c.id === id)?.gap_before_ms ?? 0;
          deliverToEngine(engine, id, gap, { buffer: cached.buffer, generation: payload.generation });
        },
        nextPlayableChunkId,
        isBuffered: (id) => buffered.has(id),
        resetDeliveryAnchor: (id) => rt.prefetcher?.resetDeliveryAnchor(id),
      });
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

export function refreshChunkDurations(doc: Document, rt?: PlayerRuntime): void {
  if (!doc.engine_id || !doc.voice_id) return;
  const seq = ++durationsRequestSeq;
  void api
    .getChunkDurations(doc.id, doc.engine_id, doc.voice_id)
    .then((res) => {
      if (seq !== durationsRequestSeq) return;
      const cur = useReaderStore.getState().currentDoc;
      if (!cur || cur.id !== doc.id) return;
      useAudioStore.getState().setChunkDurations(withoutUnread(cur, res.durations));
      if (rt) rt.synthSpeedX = res.synth_speed_x ?? null;
    })
    .catch(() => {
      // Silently ignore errors on fetching durations
    });
}

/** What the narrator doesn't read has a moment of silence for its audio, which
 * is never played: no time in the clock. */
function withoutUnread(doc: Document, durations: (number | null)[]): (number | null)[] {
  if (doc.engine_id !== RECORDING) return durations;
  const unread = new Set(getChunks().filter((c) => c.skipped).map((c) => c.index));
  return durations.map((d, i) => (unread.has(i) ? 0 : d));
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
    if (doc) refreshChunkDurations(doc, rt);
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
        // A part in the voice just switched away from is not this voice's.
        const cur = useReaderStore.getState().currentDoc;
        if (cur?.id === doc.id && (evt.engine_id !== cur.engine_id || evt.voice_id !== cur.voice_id)) return;
        if (evt.synth_speed_x != null) rt.synthSpeedX = evt.synth_speed_x;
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
