/** Builds the `PlayerApi` object exposed through the context. Every method
 * is created once (they close over the runtime and read the stores at call
 * time), so the returned object only changes identity when `isReady` or
 * `volume` -- the two values consumers actually render from -- change. */

import { useMemo } from "react";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import type { PlayerApi } from "../PlayerContext";
import { browseChapter, recenter } from "../chapterSync";
import { chapterNav, pause, play, seekRelativeSentence, seekToSentence, toggle } from "../playerActions";
import { getBlockMap, getSkipPrefs, type PlayerRuntime } from "../playerRuntime";
import { isBlockSkipped } from "../textIndex";
import { transferHere, transferToPhone } from "../../connect/transfer";

type PlayerMethods = Omit<PlayerApi, "isReady" | "volume">;

function createPlayerMethods(rt: PlayerRuntime): PlayerMethods {
  return {
    play: () => void play(rt),
    pause: () => pause(rt),
    toggle: () => toggle(rt),
    seekToSentence: (id, charOffset) => seekToSentence(rt, id, charOffset),
    seekRelativeSentence: (dir) => seekRelativeSentence(rt, dir),
    nextChapter: () => chapterNav(rt, 1),
    prevChapter: () => chapterNav(rt, -1),
    browseChapter: (id) => browseChapter(rt, id),
    recenter: () => recenter(rt),
    setSpeed: (speed) => useReaderStore.getState().updateSettings({ speed }),
    setEngineVoice: (engineId, voiceId) =>
      useReaderStore.getState().updateSettings({ engine_id: engineId, voice_id: voiceId }),
    retryFailed: () => rt.prefetcher?.retryFailed(),
    isBlockSkipped: (blockId) => {
      const d = getSkipPrefs();
      return d ? isBlockSkipped(getBlockMap().get(blockId), d) : false;
    },
    wordsForChunk: (chunkId) => decodedChunks.get(chunkId)?.words,
    timingSourceForChunk: (chunkId) => decodedChunks.get(chunkId)?.timingSource,
    getBufferedChunkIds: () => rt.engine?.getBufferedChunkIds() ?? [],
    transferHere: () => transferHere(rt),
    transferToPhone: () => transferToPhone(rt),
    setVolume: (v) => {
      // The store clamps and persists; the engine just follows it.
      useAudioStore.getState().setVolume(v);
      rt.engine?.setGain(useAudioStore.getState().volume);
    },
  };
}

export function usePlayerApi(rt: PlayerRuntime): PlayerApi {
  const isReady = useReaderStore(
    (s) => !!s.currentDoc && s.currentDoc.status === "ready" && !!s.text && s.chunks.length > 0,
  );
  const volume = useAudioStore((s) => s.volume);
  const methods = useMemo(() => createPlayerMethods(rt), [rt]);
  return useMemo(() => ({ ...methods, isReady, volume }), [methods, isReady, volume]);
}
