/** Feeds the player state to the `ListeningSessionTracker`
 * (`../listeningSessions.ts`) and posts its sessions to the api. Mounted once
 * by `PlayerProvider`; it reads the audio/reader stores only, so it needs no
 * engine access. */

import { useEffect } from "react";
import * as api from "../../api/client";
import { useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import { bookEnded } from "../playerRuntime";
import { ListeningSessionTracker, type SessionSample } from "../listeningSessions";

let active: ListeningSessionTracker | null = null;

/** Ends the running listening session now. The desktop sleep timer calls this
 * when it fires (a plain pause also ends the session, but only 2 min later). */
export function endListeningSession(): void {
  active?.endNow(Date.now());
}

function sample(): SessionSample {
  const a = useAudioStore.getState();
  return {
    docId: a.docId,
    playing: a.playbackState === "playing",
    ended: bookEnded(),
    sentenceId: a.currentSentenceId,
    speed: useReaderStore.getState().currentDoc?.speed ?? 1,
  };
}

export function useListeningSessions(): void {
  useEffect(() => {
    const tracker = new ListeningSessionTracker({
      newId: () => crypto.randomUUID(),
      // Best effort: the session is re-posted whole on the next flush.
      send: (payload, opts) => {
        api.postListeningSession(payload, opts).catch(() => {});
      },
    });
    active = tracker;
    const tick = () => tracker.update(sample(), Date.now());
    const unsub = useAudioStore.subscribe((s, prev) => {
      if (s.playbackState !== prev.playbackState || s.docId !== prev.docId) tick();
    });
    const timer = setInterval(tick, 1000);
    const onUnload = () => tracker.endNow(Date.now(), { keepalive: true });
    window.addEventListener("beforeunload", onUnload);
    return () => {
      unsub();
      clearInterval(timer);
      window.removeEventListener("beforeunload", onUnload);
      tracker.update({ ...sample(), playing: false }, Date.now());
      tracker.endNow(Date.now());
      if (active === tracker) active = null;
    };
  }, []);
}
