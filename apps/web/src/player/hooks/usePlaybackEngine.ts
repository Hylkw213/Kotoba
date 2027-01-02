/** Owns the `MediaElementEngine` + `Highlighter` lifecycle: builds them
 * once per opened, ready document, applies speed changes, gates synthesis
 * on playback state, and tears everything down on unmount. */

import { useEffect, useRef } from "react";
import * as api from "../../api/client";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { isReadable } from "../../lib/readable";
import { useReaderStore } from "../../store/reader";
import { MediaElementEngine } from "../MediaElementEngine";
import { Highlighter } from "../Highlighter";
import { toMediaSessionPlaybackState } from "../mediaSession";
import { walkOnNeedChunk, type NeedChunkDeps } from "../needChunk";
import { mediaPositionStateFor, wholeDocumentPositionState } from "../playbackMath";
import { syncChapterForChunk } from "../chapterSync";
import { StallWatchdog } from "../stallWatchdog";
import { RECORDING } from "../../lib/recording";
import { classifyStall, isAudioReady } from "../stallDiagnosis";
import { startsInCjk } from "../../lib/language";
import { HOLD_LOOKAHEAD, startHoldS, type UpcomingPart } from "../startHold";
import {
  chunkInfoMapFor,
  defaultStartChunk,
  getBlockMap,
  getChunks,
  getDoc,
  getSkipPrefs,
  getSkipState,
  getSentenceMap,
  isActivePlaybackState,
  nextPlayableChunkId,
  type PlayerRuntime,
  NOTHING_READ,
  recordingStopsAt,
} from "../playerRuntime";
import { chunkForSentence, hasPlayableAfter, sentenceRangesForChunk } from "../textIndex";
import { play } from "../playerActions";
import { settleAt } from "./usePositionPersistence";
import { ensurePrefetcherForSettings, refreshChunkDurations } from "./usePrefetch";

/** `MediaElementEngine`'s `mediaSourceFactory` dependency -- reads the
 * GLOBAL rather than an imported binding so tests can stub
 * `globalThis.MediaSource`. */
function getMediaSourceCtor(): typeof MediaSource {
  const ctor = (window as unknown as { MediaSource?: typeof MediaSource }).MediaSource;
  if (!ctor) throw new Error("MediaSource is not supported in this browser");
  return ctor;
}

/** Length of a part that isn't made yet (the api's scheduler assumes the same). */
const ESTIMATED_CHARS_PER_S = 15;
const ESTIMATED_CJK_CHARS_PER_S = 6;

/** Why the player looks wedged, or null if it is legitimately waiting.
 * "Wedged" = the audio the element needs next (the chunk at the playhead,
 * or the one after it) is ready on the server per the readiness map, yet
 * we are still buffering. */
function diagnoseStall(rt: PlayerRuntime): string | null {
  const engine = rt.engine;
  const pos = engine?.currentPosition();
  if (!engine || !pos || engine.isHoldingStart()) return null;
  const readiness = useAudioStore.getState().readiness;
  const next = nextPlayableChunkId(pos.chunkId);
  const stall = classifyStall(pos.chunkId, next, readiness, new Set(engine.getBufferedChunkIds()));
  if (stall?.kind === "unappended") {
    const where = decodedChunks.has(stall.chunkId) ? "cached but never appended" : "not fetched/delivered";
    return `${stall.chunkId} is ready on the server but ${where}`;
  }
  if (next && !engine.getBufferedChunkIds().includes(next) && rt.prefetcher?.isAwaitingDelivery(next)) {
    return `${next} was fetched but never delivered (in-order delivery is stuck)`;
  }
  if (stall?.kind === "gap") {
    return `${stall.chunkId} and ${stall.nextId} are both buffered but the element is waiting (timeline gap?)`;
  }
  return null;
}

/** The next `count` parts to be played after `chunkId`, for `startHoldS`. */
function upcomingParts(chunkId: string, count: number): UpcomingPart[] {
  const { chunkDurationsS, readiness } = useAudioStore.getState();
  const chunks = getChunks();
  const out: UpcomingPart[] = [];
  for (let id = nextPlayableChunkId(chunkId); id && out.length < count; id = nextPlayableChunkId(id)) {
    const i = chunks.findIndex((c) => c.id === id);
    const text = chunks[i].normalized_text || chunks[i].text;
    out.push({
      audioS: chunkDurationsS?.[i] ?? text.length / (startsInCjk(text) ? ESTIMATED_CJK_CHARS_PER_S : ESTIMATED_CHARS_PER_S),
      ready: isAudioReady(readiness[id]) || chunkDurationsS?.[i] != null,
    });
  }
  return out;
}

/** One recovery attempt: rebuild the engine's buffer from the playhead
 * (re-delivering whatever is in the decoded cache, via `onNeedChunk`'s
 * walk) and force-refetch whatever isn't cached, bypassing any
 * failed/backoff/in-flight state the Prefetcher is stuck in. */
function recoverFromStall(rt: PlayerRuntime, reason: string): void {
  const engine = rt.engine;
  const pos = engine?.currentPosition();
  if (!engine || !pos) return;
  console.error(`Kotoba player: recovering from stalled playback at ${pos.chunkId} (${reason})`);
  engine.logDiagnostics?.(`watchdog recovery (${reason})`);
  const next = nextPlayableChunkId(pos.chunkId);
  if (next && !engine.getBufferedChunkIds().includes(next) && rt.prefetcher?.isAwaitingDelivery(next)) {
    // In-order delivery is wedged behind a chunk the engine already has:
    // re-anchoring at the playhead flushes what's held back, in order,
    // straight onto the end of the buffer. No seek (a full reset would
    // re-deliver from the cache and could append out of order).
    rt.prefetcher.resetDeliveryAnchor(pos.chunkId);
    return;
  }
  // Seek first: it bumps the engine's generation, so the forced fetches
  // below are stamped with the new one and aren't dropped as stale.
  engine.seekToChunk(pos.chunkId, pos.offsetS, { force: true, resolveOffsetS: pos.resolveOffsetS });
  const readiness = useAudioStore.getState().readiness;
  let id: string | undefined = pos.chunkId;
  for (let i = 0; i < 3 && id; i++) {
    if (isAudioReady(readiness[id]) && !decodedChunks.has(id)) rt.prefetcher?.requestChunk(id, { force: true });
    id = nextPlayableChunkId(id);
  }
  rt.prefetcher?.setPlayhead(pos.chunkId);
}

export function usePlaybackEngine(rt: PlayerRuntime): void {
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunkCount = useReaderStore((s) => s.chunks.length);
  const playbackState = useAudioStore((s) => s.playbackState);

  // --- Synthesis follows playback, not "document open". ---
  // Active playback: arm the prefetcher (fetch + priority requests) and tell
  // the scheduler this doc is playing so it forward-fills ahead of the
  // playhead. Paused/idle/ended: disarm and tell the scheduler to stop --
  // unless the user opted the doc into background generation, which the
  // server keeps going regardless (see scheduler.py `pause()`).
  useEffect(() => {
    const d = getDoc();
    if (!d || !isReadable(d)) return;
    if (isActivePlaybackState(playbackState)) {
      rt.prefetcher?.arm();
      void api.postSynthesisResume(d.id).catch(() => {});
    } else {
      rt.prefetcher?.disarm();
      void api.postSynthesisPause(d.id).catch(() => {});
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playbackState, doc?.id]);

  // Leaving a document (navigating to another one / closing it) counts as
  // stopping: the scheduler's playing mark would otherwise linger for the
  // TTL (~15 min) after the reader is gone.
  useEffect(() => {
    const id = doc?.id;
    if (!id) return;
    return () => {
      void api.postSynthesisPause(id).catch(() => {});
    };
  }, [doc?.id]);

  // --- Set up engine/highlighter once per opened, ready document. ---
  useEffect(() => {
    if (!doc || !isReadable(doc) || !text || chunkCount === 0) return;
    // The audio store is empty when the same book came back with another text.
    if (rt.docId === doc.id && rt.engine && useAudioStore.getState().docId === doc.id) return;
    const goOn = rt.docId === doc.id && !!rt.engine && isActivePlaybackState(rt.engine.getState());
    rt.docId = doc.id;
    rt.resume = { kind: goOn ? "moved" : "new" };
    rt.readWithoutVoice = false;
    rt.playFrom = null;
    rt.lastSettingsKey = null;
    rt.lastPlayheadChunk = null;

    rt.highlighter?.stop();
    rt.stallWatchdog?.stop();
    rt.prefetcher?.destroy();
    rt.engine?.destroy();

    const chunks = getChunks();
    const blockMap = getBlockMap();

    useAudioStore.getState().initForDoc(doc.id, {
      e: doc.engine_id ?? "",
      v: doc.voice_id ?? "",
      s: api.formatSpeed(doc.speed),
    });
    useAudioStore.getState().setReadiness(useReaderStore.getState().readiness);

    const appendFailures = new Map<string, number>();
    const engine: MediaElementEngine = new MediaElementEngine({
      elementFactory: () => new Audio(),
      mediaSourceFactory: () => new (getMediaSourceCtor())(),
      hasMoreAfter: (chunkId) => {
        // "Don't know" (no skip state, or the chunk list is reloading) must
        // answer "more to come": a false here ends the MediaSource stream,
        // which would stop playback mid-book as if it had finished.
        const skip = getSkipState();
        const chunks = getChunks();
        if (!skip || !chunks.some((c) => c.id === chunkId)) return true;
        if (useReaderStore.getState().textPartial) return true; // the rest is being prepared
        return hasPlayableAfter(chunks, skip.blocks, skip.prefs, chunkId);
      },
      startHoldS: (_target, bufferedS, lastChunkId) =>
        startHoldS(bufferedS, upcomingParts(lastChunkId, HOLD_LOOKAHEAD), getDoc()?.speed ?? 1, rt.synthSpeedX),
      onAppendFailed: (chunkId, err) => {
        // The Prefetcher already counts this chunk delivered and never
        // resends it. Rebuild from the playhead (re-delivers from the decoded
        // cache, refetches what's missing). Deferred: we're inside the
        // engine's append queue. Bounded so a chunk that can never be
        // appended (corrupt data) can't loop; the stall watchdog's backoff
        // keeps retrying beyond that.
        const n = (appendFailures.get(chunkId) ?? 0) + 1;
        appendFailures.set(chunkId, n);
        if (n > 3) return;
        setTimeout(() => {
          if (rt.engine === engine) recoverFromStall(rt, `append of ${chunkId} failed: ${String(err)}`);
        }, 0);
      },
      onNeedChunk: (chunkId) => {
        // The walk logic lives in `walkOnNeedChunk` for testability; see
        // `needChunk.ts` for the algorithm.
        const deps: NeedChunkDeps<ReturnType<typeof decodedChunks.get>> = {
          getCached: (id) => decodedChunks.get(id),
          resetDeliveryAnchor: (id) => {
            rt.prefetcher?.resetDeliveryAnchor(id);
          },
          schedule: (id, cached) => {
            if (cached) {
              const chunk = getChunks().find((c) => c.id === id);
              // Synchronous within the `seekToChunk()` call that triggered
              // this walk, so "current generation" here always matches what
              // `MediaElementEngine` just set.
              rt.engine?.appendChunk(
                { id },
                cached.buffer,
                chunk?.gap_before_ms ?? 0,
                rt.engine?.getGeneration(),
              );
            }
          },
          nextPlayableChunkId,
          requestChunk: (id) => {
            rt.prefetcher?.requestChunk(id);
          },
        };
        walkOnNeedChunk(chunkId, deps);
      },
    });
    const watchdog = new StallWatchdog({
      diagnose: () => diagnoseStall(rt),
      recover: (reason) => recoverFromStall(rt, reason),
    });
    rt.stallWatchdog = watchdog;
    engine.setListener((s) => {
      if (rt.gap) {
        // Still "playing" to everyone else, also while a seek made in the gap lands.
        if (s !== "playing") return watchdog.onState(s);
        rt.gap.cancel();
        rt.gap = null;
      }
      useAudioStore.getState().setPlaybackState(s);
      if (s === "ended" && recordingStopsAt(useAudioStore.getState().currentChunkId)) useReaderStore.getState().setNotice(NOTHING_READ);
      watchdog.onState(s);
      // Tell other tabs to pause the instant playback actually starts (not
      // "loading"/"buffering"/"seeking") -- see `lib/tabLock.ts`.
      if (s === "playing") rt.tabLock?.announcePlay(doc.id);
      // Mirrors this state into `navigator.mediaSession.playbackState` --
      // see `mediaSession.ts`'s module docstring.
      rt.mediaSession?.setPlaybackState(toMediaSessionPlaybackState(s));
    });
    rt.engine = engine;
    engine.setGain(useAudioStore.getState().volume);
    engine.setPlaybackRate(doc.speed || 1);

    // Prevent clock jitter at chunk boundaries by making playhead updates
    // atomic:
    // - When chunkId changes (chunk boundary): call setPlayhead()
    //   IMMEDIATELY with chunk-change work (chapter sync, prefetcher
    //   playhead, media position) so currentChunkId and positionOffsetS
    //   never get out of sync
    // - Otherwise (same chunk): throttle positionOffsetS updates to ~4 Hz
    //   (250ms) for smooth clock animation without excessive re-renders
    // - Sentence/word highlight updates are not throttled (see below)
    let lastPositionOffsetMs = 0;
    let lastSentenceId: string | null = null;
    let lastWordIndex: number | null = null;
    // Feeds the Media Session's `setPositionState` -- WHOLE-DOCUMENT
    // duration/position, not "within the currently-playing chunk" (see
    // `wholeDocumentPositionState`'s docstring in `playbackMath.ts`).
    // `chunkDurationsS` is the server-synthesized per-chunk duration array,
    // the same one `PlayerBar`'s visible clock reads. `offsetS` is
    // `MediaElementEngine`'s media-time offset (unscaled by `playbackRate`),
    // and `playbackRate` is the REAL configured speed so the OS can
    // extrapolate correctly between `setPositionState` calls.
    const updateMediaPositionState = (chunkId: string, offsetS: number) => {
      const chunkIndex = getChunks().findIndex((c) => c.id === chunkId);
      const speed = getDoc()?.speed ?? 1;
      const whole = wholeDocumentPositionState(useAudioStore.getState().chunkDurationsS, chunkIndex, offsetS);
      rt.mediaSession?.setPositionState(mediaPositionStateFor(whole?.durationS, whole?.positionS ?? 0, speed));
    };
    const throttledOnUpdate = (chunkId: string, result: any, offsetS: number) => {
      const now = Date.now();
      const chunkIdChanged = chunkId !== rt.lastPlayheadChunk;

      if (chunkIdChanged) {
        useAudioStore.getState().setPlayhead(chunkId, offsetS);
        lastPositionOffsetMs = now;

        rt.lastPlayheadChunk = chunkId;
        syncChapterForChunk(rt, chunkId);
        rt.prefetcher?.setPlayhead(chunkId);
        updateMediaPositionState(chunkId, offsetS);
      } else if (now - lastPositionOffsetMs >= 250) {
        lastPositionOffsetMs = now;
        useAudioStore.getState().setPlayhead(chunkId, offsetS);
        updateMediaPositionState(chunkId, offsetS);
      }

      // The highlight is NOT throttled: it must land on every word, and
      // words are short. At the speeds this is actually used at, plenty of
      // words ("and", "the", "to") last 50-100ms, so any time-based gate
      // here skips several words and then lands on whichever one happened
      // to be current when the gate reopened -- which reads as the
      // highlight jumping to random words rather than following the voice.
      // `Highlighter` already calls `onUpdate` only when the (sentence,
      // word) pair changes (plus a 4 Hz clock tick), so this is at most one
      // store write per spoken word; `TextView` memoizes per block so only
      // the block holding the active sentence re-renders.
      if (result.sentenceId !== lastSentenceId || result.wordIndex !== lastWordIndex) {
        lastSentenceId = result.sentenceId;
        lastWordIndex = result.wordIndex;
        useAudioStore.getState().setPosition(chunkId, result.sentenceId, result.wordIndex, offsetS);
      }
    };

    const highlighter = new Highlighter({
      engine,
      getChunkInfo: (id) => chunkInfoMapFor(getChunks()).get(id),
      getWordTimings: (id) => decodedChunks.get(id)?.words,
      getTimingSource: (id) => decodedChunks.get(id)?.timingSource,
      getSentenceRanges: (info) => {
        const chunk = getChunks().find((c) => c.id === info.id);
        return chunk ? sentenceRangesForChunk(chunk, getSentenceMap()) : [];
      },
      onUpdate: throttledOnUpdate,
    });
    highlighter.start();
    rt.highlighter = highlighter;

    // Prime at the saved position -- no autoplay. With no saved position,
    // prime at the first PLAYABLE chunk rather than the literal first chunk
    // (see `firstPlayableChunk`).
    const startChunk =
      (doc.position_sentence_id && chunkForSentence(chunks, doc.position_sentence_id)) ||
      defaultStartChunk(chunks, blockMap, { ...(getSkipPrefs() ?? doc), start_sentence_id: doc.start_sentence_id });
    if (startChunk) {
      engine.primeAt(startChunk.id, doc.position_sentence_id ? doc.position_offset_s : 0);
      settleAt(rt, doc.id, { chunkId: startChunk.id, offsetS: doc.position_sentence_id ? doc.position_offset_s : 0 });
      if (doc.position_sentence_id && doc.reading_progress === 1) rt.playFrom = "start";
      // Seed the store's highlight directly: the Highlighter's rAF loop is
      // already running but nothing has been appended yet, so
      // `MediaElementEngine.getChunkTiming()` would return undefined and
      // `computeHighlight` correctly reports `null` (rather than guessing
      // the chunk's first sentence, which showed the wrong sentence
      // whenever the saved position was a later sentence in the same
      // chunk). Without this seed there'd be no highlight at all (and
      // nothing for TextView to scroll to) until real playback starts.
      const initialSentenceId =
        (doc.position_sentence_id && chunkForSentence(chunks, doc.position_sentence_id) && doc.position_sentence_id) ||
        (doc.start_sentence_id && chunkForSentence(chunks, doc.start_sentence_id)?.id === startChunk.id && doc.start_sentence_id) ||
        sentenceRangesForChunk(startChunk, getSentenceMap())[0]?.id ||
        null;
      useAudioStore
        .getState()
        .setPosition(startChunk.id, initialSentenceId, null, doc.position_sentence_id ? doc.position_offset_s : 0);
    }

    if (doc.engine_id && doc.voice_id) {
      ensurePrefetcherForSettings(rt, doc);
    }
    if (goOn) {
      // With the new text of the same book. Armed here too: the state can come
      // back to what it was before the effect above sees another one.
      rt.prefetcher?.arm();
      void api.postSynthesisResume(doc.id).catch(() => {});
      void play(rt);
    }

    // No cleanup here on purpose: this effect re-runs whenever `text` or the
    // chunk count changes identity (e.g. the doc is re-opened while mounted,
    // as StrictMode's doubled open-document effect does), but the guard at
    // the top then skips the rebuild -- a cleanup that stopped the
    // Highlighter would leave it dead for the engine that is kept. The
    // Highlighter is stopped where it is replaced (above) and in
    // `usePlayerTeardown`.
    // Re-run only when a *different* document becomes ready; everything
    // else is read live through the store.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.id, doc?.status, text, chunkCount]);

  // --- More of the book can be played. ---
  // The rest of a book that was opened early has arrived, or a recording was
  // listened to further. Playback may be waiting at the end of what there was:
  // look ahead again.
  const textPartial = useReaderStore((s) => s.textPartial);
  const readiness = useReaderStore((s) => s.readiness);
  const seen = useRef({ partial: false, readiness, docId: doc?.id });
  useEffect(() => {
    const before = seen.current;
    seen.current = { partial: textPartial, readiness, docId: doc?.id };
    const more =
      (before.partial && !textPartial) || (doc?.engine_id === RECORDING && before.docId === doc.id && before.readiness !== readiness);
    if (!more || rt.docId !== doc?.id || chunkCount === 0) return;
    const audio = useAudioStore.getState();
    // Audio that landed while the list was being fetched stays `ready`.
    const landed = Object.entries(audio.readiness).filter(([, status]) => isAudioReady(status));
    audio.setReadiness({ ...readiness, ...Object.fromEntries(landed) });
    const playhead = audio.currentChunkId ?? rt.lastPlayheadChunk;
    if (playhead) rt.prefetcher?.setPlayhead(playhead);
    rt.prefetcher?.retryFailed();
    if (doc) refreshChunkDurations(doc);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [textPartial, readiness, chunkCount, doc?.id]);

  // --- React to engine/voice/speed settings changes (cold-open with
  // settings already set, or a live switch via setSpeed/setEngineVoice).
  // Speed is applied directly to the engine's `playbackRate`;
  // `ensurePrefetcherForSettings` no-ops for a speed-only change, so this
  // does NOT rebuild the Prefetcher or reseek just because the speed moved.
  useEffect(() => {
    if (!doc || !rt.engine) return;
    rt.engine.setPlaybackRate(doc.speed || 1);
    if (doc.engine_id && doc.voice_id) ensurePrefetcherForSettings(rt, doc);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [doc?.engine_id, doc?.voice_id, doc?.speed]);
}

/** Full teardown on unmount. Must be called AFTER `usePositionPersistence`
 * so the final position save (its effect cleanup) runs while the engine
 * still exists -- cleanups run in declaration order. */
export function usePlayerTeardown(rt: PlayerRuntime): void {
  useEffect(() => {
    return () => {
      rt.highlighter?.stop();
      rt.stallWatchdog?.stop();
      rt.stallWatchdog = null;
      rt.prefetcher?.destroy();
      rt.engine?.destroy();
      decodedChunks.setOnEvict(undefined);
      // Forget the destroyed objects: the setup effect skips when
      // `rt.docId === doc.id && rt.engine`, so under StrictMode's simulated
      // unmount/remount (and Fast Refresh) it would otherwise keep a dead
      // engine + Prefetcher forever -- nothing is ever fetched, and Play
      // shows "Buffering" indefinitely.
      rt.highlighter = null;
      rt.prefetcher = null;
      rt.engine = null;
      rt.docId = null;
      rt.lastSettingsKey = null;
      rt.lastPlayheadChunk = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
