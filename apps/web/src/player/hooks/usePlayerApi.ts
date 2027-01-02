/** Builds the `PlayerApi` object exposed through the context. Every method
 * is created once (they close over the runtime and read the stores at call
 * time), so the returned object only changes identity when `isReady` or
 * `volume` -- the two values consumers actually render from -- change. */

import { useMemo } from "react";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { isReadable } from "../../lib/readable";
import { useReaderStore } from "../../store/reader";
import type { PlayerApi } from "../PlayerContext";
import { browseChapter, recenter } from "../chapterSync";
import { changeSpeed, chapterNav, pause, play, readTo, saySlowly, seekRelativeSentence, seekToSentence, skipByInterval, toggle } from "../playerActions";
import { getSkipState, type PlayerRuntime } from "../playerRuntime";
import { isBlockSkipped } from "../textIndex";
import { toggleBookmarkAtCurrentSpot } from "../bookmarkActions";
import { ensurePrefetcherForSettings, refreshChunkDurations } from "./usePrefetch";
import { openAt } from "../../connect/commands";
import { transferHere, transferToPhone } from "../../connect/transfer";

type PlayerMethods = Omit<PlayerApi, "isReady" | "volume">;

function createPlayerMethods(rt: PlayerRuntime): PlayerMethods {
  return {
    play: () => void play(rt),
    pause: () => pause(rt),
    toggle: () => toggle(rt),
    seekToSentence: (id, charOffset) => seekToSentence(rt, id, charOffset),
    seekRelativeSentence: (dir) => seekRelativeSentence(rt, dir),
    saySlowly: () => saySlowly(rt),
    skip: (dir) => skipByInterval(rt, dir),
    toggleBookmarkHere: () => void toggleBookmarkAtCurrentSpot(rt),
    nextChapter: () => chapterNav(rt, 1),
    prevChapter: () => chapterNav(rt, -1),
    browseChapter: (id, opts) => browseChapter(rt, id, opts),
    recenter: () => recenter(rt),
    readTo: (id, end) => readTo(rt, id, end),
    setSpeed: changeSpeed,
    setEngineVoice: (engineId, voiceId, fromChunkId) =>
      useReaderStore.getState().updateSettings({
        engine_id: engineId,
        voice_id: voiceId,
        // Parts before this one keep the voice they were heard in (#161).
        from_chunk_id: fromChunkId ?? rt.engine?.currentPosition()?.chunkId ?? useAudioStore.getState().currentChunkId,
      }),
    reloadAudio: () => {
      const doc = useReaderStore.getState().currentDoc;
      if (!doc || !rt.engine || rt.lastSettingsKey === null) return;
      rt.lastSettingsKey = "";
      ensurePrefetcherForSettings(rt, doc);
      refreshChunkDurations(doc, rt);
    },
    retryFailed: async () => {
      const doc = useReaderStore.getState().currentDoc;
      // A part the api gave up on stays that way until it is told to try again.
      // Without a connection, fetching the audio says so.
      if (doc) await useReaderStore.getState().retryGeneration(doc.id).catch(() => {});
      rt.prefetcher?.retryFailed();
    },
    isBlockSkipped: (blockId) => {
      const skip = getSkipState();
      return skip ? isBlockSkipped(skip.blocks.get(blockId), skip.prefs) : false;
    },
    wordsForChunk: (chunkId) => decodedChunks.get(chunkId)?.words,
    timingSourceForChunk: (chunkId) => decodedChunks.get(chunkId)?.timingSource,
    jumpedTo: (chunkId) => rt.jumpedTo === chunkId,
    getBufferedChunkIds: () => rt.engine?.getBufferedChunkIds() ?? [],
    openAndPlay: (docId) => openAt(rt, { docId, autoplay: true }),
    transferHere: () => transferHere(rt),
    transferToPhone: () => transferToPhone(rt),
    setVolume: (v) => {
      // The store clamps and persists; the engine just follows it.
      useAudioStore.getState().setVolume(v);
      rt.engine?.setGain(useAudioStore.getState().volume);
    },
    setFadeGain: (m) => {
      // Engine only (the store keeps the user's real volume).
      rt.engine?.setGain(useAudioStore.getState().volume * Math.min(1, Math.max(0, m)));
    },
  };
}

export function usePlayerApi(rt: PlayerRuntime): PlayerApi {
  const isReady = useReaderStore(
    (s) => !!s.currentDoc && isReadable(s.currentDoc) && !!s.text && s.chunks.length > 0,
  );
  const volume = useAudioStore((s) => s.volume);
  const methods = useMemo(() => createPlayerMethods(rt), [rt]);
  return useMemo(() => ({ ...methods, isReady, volume }), [methods, isReady, volume]);
}
