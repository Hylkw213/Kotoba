/** This computer's PlaybackState, as `PUT /api/desktop/now-playing` wants it. */

import type { DesktopPlaybackState } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { playingChunkChapterId } from "../player/chapterSync";
import { computeClock } from "../player/clock";
import { currentSpot } from "../player/hooks/usePositionPersistence";
import { getChunks, getDoc, getText, isActivePlaybackState, type PlayerRuntime } from "../player/playerRuntime";

/** Null while no book is loaded and ready to play. Position/duration are
 * media time at base speed (the same unit the phone reports); `sentence_id`
 * and `offset_s` are exactly what the position persistence would save. */
export function buildDesktopState(rt: PlayerRuntime): DesktopPlaybackState | null {
  const doc = getDoc();
  const chunks = getChunks();
  if (!doc || doc.status !== "ready" || chunks.length === 0 || !rt.engine) return null;
  const audio = useAudioStore.getState();
  if (audio.docId !== doc.id) return null;
  const idx = audio.currentChunkId ? chunks.findIndex((c) => c.id === audio.currentChunkId) : -1;
  const clock = computeClock(
    doc.total_words ?? 0,
    1,
    idx,
    chunks.length,
    audio.positionOffsetS,
    audio.chunkDurationsS ?? undefined,
  );
  const chapterId = playingChunkChapterId() ?? useReaderStore.getState().currentChapterId;
  const chapter = getText()?.chapters.find((c) => c.id === chapterId);
  const spot = currentSpot(rt, doc.id);
  return {
    doc_id: doc.id,
    title: doc.title ?? null,
    chapter_title: chapter?.title && chapter.title !== doc.title ? chapter.title : null,
    playing: isActivePlaybackState(audio.playbackState),
    position_ms: Math.round(clock.elapsedEstimateS * 1000),
    duration_ms: clock.totalEstimateS > 0 ? Math.round(clock.totalEstimateS * 1000) : null,
    speed: doc.speed > 0 ? doc.speed : 1,
    sentence_id: spot?.sentenceId ?? null,
    offset_s: spot ? spot.offsetS : null,
  };
}
