/** Where to stop after each word (`WordTiming.stop`), for the paces that stop
 * between words. The api listens to the audio for it, and looks up better word
 * times first when the audio is older than those: that can take seconds, so it
 * is asked only while such a pace is on, a few chunks ahead. */

import { audioUrl } from "../api/client";
import type { ChunkAudioMeta } from "../api/types";
import { wordsInUnits } from "../lib/codePoints";
import { decodedChunks, useAudioStore, type DecodedChunk } from "../store/audio";
import { getChunks, getDoc } from "./playerRuntime";

const AHEAD = 2;
/** The voice engine can be busy or away. */
const RETRY_MS = 20_000;

let busy = false;
const triedAt = new WeakMap<DecodedChunk, number>();

/** Asks for the chunk at the playhead and the next ones, one at a time. */
export async function wantStops(chunkId: string): Promise<void> {
  if (busy) return;
  const chunks = getChunks();
  const from = chunks.findIndex((c) => c.id === chunkId);
  const doc = getDoc();
  const key = useAudioStore.getState().settingsKey;
  if (from < 0 || !doc || !key) return;
  for (const { id } of chunks.slice(from, from + 1 + AHEAD)) {
    const entry = decodedChunks.get(id);
    if (!entry || entry.words.length === 0 || entry.words[0].stop !== undefined) continue;
    if (Date.now() - (triedAt.get(entry) ?? -Infinity) < RETRY_MS) continue;
    triedAt.set(entry, Date.now());
    busy = true;
    try {
      const res = await fetch(`${audioUrl(doc.id, id, key, "json")}&stops=1`);
      if (!res.ok) return;
      const meta = (await res.json()) as ChunkAudioMeta;
      // The entry itself, so audio made or fetched again meanwhile keeps its own.
      if (meta.words?.length) {
        entry.words = wordsInUnits(meta.words, chunks.find((c) => c.id === id)?.text);
        entry.timingSource = meta.timing_source;
      }
    } catch {
      // Without them it stops between the words' own times, or reads slower.
    } finally {
      busy = false;
    }
    return;
  }
}
