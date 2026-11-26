/** Shared classification of "why is playback buffering?", used by both the
 * stall watchdog (`usePlaybackEngine`'s `diagnoseStall`) and the player
 * bar's status line, so the two can never disagree.
 *
 * The audio the element needs is the chunk at the playhead and the one
 * after it. NOTE the playhead chunk is, by definition, nearly always ready
 * (it was just played); what decides whether a long buffer is "wedged" or
 * "waiting on synthesis" is whether the NEXT chunk is ready. */

export type StallKind =
  /** Audio is ready on the server but not in the SourceBuffer. */
  | { kind: "unappended"; chunkId: string }
  /** Both chunks are in the SourceBuffer yet the element is waiting. */
  | { kind: "gap"; chunkId: string; nextId: string }
  /** The next chunk simply isn't made yet: generation is behind playback. */
  | { kind: "waiting"; chunkId: string };

export const isAudioReady = (status: string | undefined): boolean => status === "ready" || status === "degraded";

export function classifyStall(
  currentId: string,
  nextId: string | undefined,
  readiness: Record<string, string | undefined>,
  buffered: ReadonlySet<string>,
): StallKind | null {
  for (const id of [currentId, nextId]) {
    if (!id || !isAudioReady(readiness[id]) || buffered.has(id)) continue;
    return { kind: "unappended", chunkId: id };
  }
  if (nextId && buffered.has(currentId) && isAudioReady(readiness[nextId]) && buffered.has(nextId)) {
    return { kind: "gap", chunkId: currentId, nextId };
  }
  if (nextId && !isAudioReady(readiness[nextId]) && readiness[nextId] !== "failed") {
    return { kind: "waiting", chunkId: nextId };
  }
  return null;
}
