/** Plays voice samples, one at a time, and never over the book: a book that
 * is playing is paused for the sample and carries on after it. If the book
 * is started while a sample plays, the sample stops.
 *
 * Used by the voice picker and the Prepare dialog. */
import { useCallback, useEffect, useRef, useState } from "react";
import { usePlayerOptional } from "../player/PlayerContext";
import { isActivePlaybackState } from "../player/playerRuntime";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";

export interface VoicePreview {
  /** The `key` of the sample being played. */
  playing: string | null;
  /** The last sample couldn't be made or played. */
  failed: boolean;
  /** Plays the first of `urls` that works; stops if `key` is playing. */
  toggle: (key: string, urls: string[]) => void;
  /** Stops the sample. `resume: false` leaves the book paused, for a caller
   * that first changes something and then calls `resume()`. */
  stop: (opts?: { resume?: boolean }) => void;
  /** Continues the book if a sample paused it. */
  resume: () => void;
}

export function useVoicePreview(): VoicePreview {
  const player = usePlayerOptional();
  const playerRef = useRef(player);
  playerRef.current = player;
  const [playing, setPlayingState] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const playingRef = useRef<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const urlsRef = useRef<string[]>([]);
  const pausedBookRef = useRef(false);

  // Another book was opened meanwhile: don't start that one.
  const bookId = useReaderStore((s) => s.currentDocId);
  useEffect(() => {
    pausedBookRef.current = false;
  }, [bookId]);

  const setPlaying = useCallback((key: string | null) => {
    playingRef.current = key;
    setPlayingState(key);
  }, []);

  const resume = useCallback(() => {
    if (!pausedBookRef.current) return;
    pausedBookRef.current = false;
    playerRef.current?.play();
  }, []);

  const stop = useCallback(
    ({ resume: andResume = true }: { resume?: boolean } = {}) => {
      if (playingRef.current !== null) {
        audioRef.current?.pause();
        setPlaying(null);
      }
      if (andResume) resume();
    },
    [resume, setPlaying],
  );

  /** Loads the next url of the current sample; none left = give up. */
  const playNext = useCallback(() => {
    const audio = audioRef.current;
    const url = urlsRef.current.shift();
    if (!audio || url === undefined) {
      setFailed(true);
      stop();
      return;
    }
    audio.src = url;
    audio.play().catch((err: unknown) => {
      // Replaced by another sample, or stopped: not a failure. A file that
      // can't be loaded reports through the "error" event.
      if ((err as DOMException | undefined)?.name === "NotAllowedError") stop();
    });
  }, [stop]);

  const toggle = useCallback(
    (key: string, urls: string[]) => {
      if (playingRef.current === key) {
        stop();
        return;
      }
      if (!audioRef.current) {
        audioRef.current = new Audio();
        audioRef.current.addEventListener("ended", () => stop());
        audioRef.current.addEventListener("error", () => {
          if (playingRef.current !== null) playNext();
        });
      }
      if (playerRef.current && isActivePlaybackState(useAudioStore.getState().playbackState)) {
        pausedBookRef.current = true;
        playerRef.current.pause();
      }
      setFailed(false);
      urlsRef.current = [...urls];
      setPlaying(key);
      playNext();
    },
    [playNext, setPlaying, stop],
  );

  // The book was started by hand (or another book was opened and played).
  useEffect(
    () =>
      useAudioStore.subscribe((s, prev) => {
        if (playingRef.current === null) return;
        if (isActivePlaybackState(s.playbackState) && !isActivePlaybackState(prev.playbackState)) {
          pausedBookRef.current = false;
          stop();
        }
      }),
    [stop],
  );

  // Closing the panel would otherwise leave the sample audible.
  useEffect(
    () => () => {
      stop();
      if (audioRef.current) {
        audioRef.current.pause();
        audioRef.current.src = "";
        audioRef.current = null;
      }
    },
    [stop],
  );

  return { playing, failed, toggle, stop, resume };
}
