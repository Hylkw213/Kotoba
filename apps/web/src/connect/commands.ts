/** Executes the commands the phone sends to this computer's player
 * (`desktop_command` SSE events, docs/kotoba-connect.md), and the "open this
 * book at this spot" step transfers are built on. */

import { risingNow } from "../lib/risingNow";
import type { ConnectCommand } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { navigateToDoc } from "../lib/navigate";
import { applyPositionToRuntime } from "../player/hooks/usePositionPersistence";
import { chapterNav, pause, play, seekToChunkOffset, toggle } from "../player/playerActions";
import { getChunks, getDoc, isActivePlaybackState, type PlayerRuntime } from "../player/playerRuntime";
import { clampSpeed } from "../player/constants";
import { buildDesktopState } from "./desktopState";
import { locateMediaMs } from "./timeline";

const OPEN_TIMEOUT_MS = 20_000;

/** Resolves true once `docId` is loaded, its chunks are in and the engine is
 * primed (the player builds it from the saved position), false on timeout. */
export function waitForDocReady(rt: PlayerRuntime, docId: string, timeoutMs = OPEN_TIMEOUT_MS): Promise<boolean> {
  const ready = () =>
    rt.docId === docId &&
    !!rt.engine &&
    getDoc()?.id === docId &&
    getDoc()?.status === "ready" &&
    getChunks().length > 0 &&
    useAudioStore.getState().docId === docId;
  return new Promise((resolve) => {
    if (ready()) return resolve(true);
    const finish = (ok: boolean) => {
      clearTimeout(timer);
      clearInterval(poll);
      unsubReader();
      unsubAudio();
      resolve(ok);
    };
    const check = () => {
      if (ready()) finish(true);
    };
    const unsubReader = useReaderStore.subscribe(check);
    const unsubAudio = useAudioStore.subscribe(check);
    const poll = setInterval(check, 200);
    const timer = setTimeout(() => finish(false), timeoutMs);
  });
}

/** Loads `docId` into the player at `sentenceId`/`offsetS` (the saved-position
 * meaning: offset into that sentence's chunk) and optionally plays. With no
 * sentence the book's own saved position is used. */
export async function openAt(
  rt: PlayerRuntime,
  p: { docId: string; sentenceId?: string | null; offsetS?: number | null; autoplay?: boolean },
): Promise<boolean> {
  const sameDoc = getDoc()?.id === p.docId && rt.docId === p.docId && !!rt.engine;
  // Pause first: it saves the CURRENT spot, which must not overwrite the one
  // we are about to write.
  if (sameDoc) pause(rt);
  let failedAt: number | null = null;
  if (p.sentenceId) {
    await useReaderStore
      .getState()
      .updateDocumentPositionById(p.docId, {
        position_sentence_id: p.sentenceId,
        position_offset_s: p.offsetS ?? 0,
      })
      .catch(() => {
        failedAt = risingNow();
      });
  }
  if (!sameDoc) navigateToDoc(p.docId);
  if (!(await waitForDocReady(rt, p.docId))) return false;
  if (sameDoc && p.sentenceId) {
    applyPositionToRuntime(rt, { position_sentence_id: p.sentenceId, position_offset_s: p.offsetS ?? 0 });
    // The api doesn't have it: the next save tells it.
    if (failedAt !== null && rt.settled) {
      rt.unsaved = { ...rt.settled, at: failedAt };
      rt.settled = null;
    }
  }
  // The caller picked this exact spot (a handover): resume there, no rewind.
  if (p.sentenceId) rt.resume = { kind: "moved" };
  if (p.autoplay) await play(rt);
  return true;
}

function currentMediaMs(rt: PlayerRuntime): number | null {
  return buildDesktopState(rt)?.position_ms ?? null;
}

function seekToMediaMs(rt: PlayerRuntime, ms: number): void {
  const doc = getDoc();
  if (!doc) return;
  const spot = locateMediaMs(doc, getChunks(), useAudioStore.getState().chunkDurationsS, ms);
  if (spot) seekToChunkOffset(rt, spot.chunkId, spot.offsetS);
}

/** Unloads the player (the phone's view of it disappears). */
export function stopPlayer(rt: PlayerRuntime): void {
  pause(rt);
  useReaderStore.getState().closeDocument();
  if (window.location.hash) window.location.hash = "";
}

export async function executeDesktopCommand(rt: PlayerRuntime, cmd: ConnectCommand): Promise<void> {
  if (cmd.action === "open") {
    if (cmd.doc_id) {
      await openAt(rt, {
        docId: cmd.doc_id,
        sentenceId: cmd.sentence_id,
        offsetS: cmd.offset_s,
        autoplay: cmd.autoplay ?? true,
      });
    }
    return;
  }
  // Everything else acts on the loaded book.
  if (!getDoc() || !rt.engine) return;
  switch (cmd.action) {
    case "play":
      await play(rt);
      break;
    case "pause":
      pause(rt);
      break;
    case "toggle":
      toggle(rt);
      break;
    case "seek":
      if (typeof cmd.position_ms === "number") seekToMediaMs(rt, cmd.position_ms);
      break;
    case "skip": {
      const now = currentMediaMs(rt);
      if (now !== null && typeof cmd.delta_ms === "number") {
        // Seconds the listener hears: media time moves `speed` times faster.
        seekToMediaMs(rt, now + cmd.delta_ms * (getDoc()?.speed || 1));
      }
      break;
    }
    case "chapter":
      if (cmd.delta === 1 || cmd.delta === -1) {
        // Stay paused if paused (the phone does): only moves the spot.
        chapterNav(rt, cmd.delta, { keepPaused: !isActivePlaybackState(useAudioStore.getState().playbackState) });
      }
      break;
    case "speed":
      if (typeof cmd.speed === "number") await useReaderStore.getState().updateSettings({ speed: clampSpeed(cmd.speed) });
      break;
    case "stop":
      stopPlayer(rt);
      break;
  }
}
