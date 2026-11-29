/** OS/hardware media-key, Bluetooth-headset and MPRIS integration: one
 * `MediaSessionController` for the tab's lifetime wired to the player
 * actions, plus metadata (chapter / document / engine+voice) kept in sync
 * with what is playing. See `player/mediaSession.ts` for the controller. */

import { useEffect } from "react";
import { useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import { MediaSessionController } from "../mediaSession";
import { chapterNav, pause, play, seekByOffset } from "../playerActions";
import { blockMapFor, type PlayerRuntime } from "../playerRuntime";
import { skipBackS, skipForwardS } from "../skipIntervals";
import { chapterIdForChunk } from "../textIndex";

export function useMediaSessionSync(rt: PlayerRuntime): void {
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const engines = useReaderStore((s) => s.engines);
  // Reactive -- the metadata effect must re-run whenever the playing chunk
  // (and therefore possibly the playing chapter) changes.
  const currentChunkId = useAudioStore((s) => s.currentChunkId);

  useEffect(() => {
    const controller = new MediaSessionController({
      onPlay: () => void play(rt),
      onPause: () => pause(rt),
      // No distinct "stop" behavior in this app's model -- same as pause.
      onStop: () => pause(rt),
      onPreviousTrack: () => chapterNav(rt, -1),
      onNextTrack: () => chapterNav(rt, 1),
      onSeekBackward: (offsetS) => seekByOffset(rt, -offsetS),
      onSeekForward: (offsetS) => seekByOffset(rt, offsetS),
    }, {
      // Read the live setting at event time -- no re-attach needed when it changes.
      getSeekBackwardS: () => skipBackS(useReaderStore.getState().settings),
      getSeekForwardS: () => skipForwardS(useReaderStore.getState().settings),
    });
    controller.attach();
    rt.mediaSession = controller;
    return () => {
      controller.detach();
      rt.mediaSession = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // title = the chapter actually playing (or about to resume), artist = the
  // document title, album = "<engine display name> · <voice name>".
  useEffect(() => {
    const controller = rt.mediaSession;
    if (!controller) return;
    if (!doc) {
      controller.setMetadata(null);
      return;
    }
    const chunk = currentChunkId ? chunks.find((c) => c.id === currentChunkId) : undefined;
    const chapterId = chapterIdForChunk(chunk, blockMapFor(text));
    const chapterTitle = (chapterId && text?.chapters.find((c) => c.id === chapterId)?.title) || doc.title;
    const engine = engines.find((e) => e.id === doc.engine_id);
    const voiceName = engine?.voices.find((v) => v.id === doc.voice_id)?.name;
    const album = engine ? [engine.display_name, voiceName].filter(Boolean).join(" · ") : "";
    controller.setMetadata({ title: chapterTitle, artist: doc.title, album });
  }, [doc, currentChunkId, chunks, text, engines]);
}
