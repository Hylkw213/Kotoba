/** Reports this computer's PlaybackState to the api so the phone can show and
 * control it (docs/kotoba-connect.md): once on load/play/pause/seek/chapter/
 * speed changes, every 10 s while playing, DELETE when the player closes.
 * Fire-and-forget; requests are serialised and coalesced to the latest. Also
 * enforces "one player at a time": starting to play pauses a playing phone. */

import { useEffect } from "react";
import { deleteDesktopNowPlaying, postPhoneCommand, putDesktopNowPlaying } from "../api/client";
import type { DesktopPlaybackState } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import type { PlayerRuntime } from "../player/playerRuntime";
import { phoneIsPlaying } from "./connectStore";
import { buildDesktopState } from "./desktopState";

export const HEARTBEAT_MS = 10_000;
const TICK_MS = 500;
const SEND_DEBOUNCE_MS = 150;
/** A position this far off from where the last report predicts = a seek. */
const SEEK_DRIFT_MS = 2000;

/** Sends at most one request at a time, keeping only the newest pending one
 * (a PUT must never overtake the DELETE before it). */
export class LatestOnlySender {
  private inflight = false;
  private pending: (() => Promise<unknown>) | null = null;
  send(op: () => Promise<unknown>): void {
    if (this.inflight) {
      this.pending = op;
      return;
    }
    this.inflight = true;
    void op()
      .catch(() => {})
      .finally(() => {
        this.inflight = false;
        const next = this.pending;
        this.pending = null;
        if (next) this.send(next);
      });
  }
}

/** Does `next` differ from the last report in a way worth reporting now? */
export function needsReport(
  last: { state: DesktopPlaybackState; at: number } | null,
  next: DesktopPlaybackState,
  now: number,
): boolean {
  if (!last) return true;
  const a = last.state;
  if (
    a.doc_id !== next.doc_id ||
    a.playing !== next.playing ||
    a.chapter_title !== next.chapter_title ||
    a.speed !== next.speed ||
    (a.sentence_id === null) !== (next.sentence_id === null)
  ) {
    return true;
  }
  if (next.playing && now - last.at >= HEARTBEAT_MS) return true;
  const predicted = a.position_ms + (a.playing ? (now - last.at) * a.speed : 0);
  return Math.abs(next.position_ms - predicted) > SEEK_DRIFT_MS;
}

export function useDesktopReporter(rt: PlayerRuntime): void {
  useEffect(() => {
    const sender = new LatestOnlySender();
    let last: { state: DesktopPlaybackState; at: number } | null = null;
    let reportedAny = false;
    let wasPlaying = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    function flush(): void {
      timer = null;
      const next = buildDesktopState(rt);
      if (!next) return;
      last = { state: next, at: Date.now() };
      reportedAny = true;
      sender.send(() => putDesktopNowPlaying(next));
    }

    function evaluate(): void {
      const now = Date.now();
      const next = buildDesktopState(rt);
      if (!next) {
        wasPlaying = false;
        if (timer) {
          clearTimeout(timer);
          timer = null;
        }
        if (reportedAny) {
          reportedAny = false;
          last = null;
          sender.send(() => deleteDesktopNowPlaying());
        }
        return;
      }
      // One player at a time: we just started; stop a playing phone.
      if (next.playing && !wasPlaying && phoneIsPlaying(now)) {
        void postPhoneCommand({ action: "pause" }).catch(() => {});
      }
      wasPlaying = next.playing;
      if (!timer && needsReport(last, next, now)) timer = setTimeout(flush, SEND_DEBOUNCE_MS);
    }

    const unsubAudio = useAudioStore.subscribe((s, prev) => {
      if (s.playbackState !== prev.playbackState || s.docId !== prev.docId || s.currentSentenceId !== prev.currentSentenceId) {
        evaluate();
      }
    });
    const unsubReader = useReaderStore.subscribe((s, prev) => {
      if (s.currentDoc?.id !== prev.currentDoc?.id || s.currentDoc?.speed !== prev.currentDoc?.speed || s.currentChapterId !== prev.currentChapterId) {
        evaluate();
      }
    });
    const interval = setInterval(evaluate, TICK_MS);
    const onUnload = () => {
      if (reportedAny) void deleteDesktopNowPlaying({ keepalive: true }).catch(() => {});
    };
    window.addEventListener("beforeunload", onUnload);
    evaluate();
    return () => {
      unsubAudio();
      unsubReader();
      clearInterval(interval);
      if (timer) clearTimeout(timer);
      window.removeEventListener("beforeunload", onUnload);
      if (reportedAny) void deleteDesktopNowPlaying({ keepalive: true }).catch(() => {});
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
