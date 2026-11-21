import { useCallback, useEffect, useRef, useState } from "react";
import type { AudioMode } from "../api/types";
import { useReaderStore } from "../store/reader";
import { IconAudioFull, IconAudioSave, IconAudioStream } from "./icons";

/** Per-book audio mode (ADR 0033): the reader top-bar icon cycles
 * stream -> save -> full -> stream. */
const NEXT: Record<AudioMode, AudioMode> = { stream: "save", save: "full", full: "stream" };

const LABEL: Record<AudioMode, string> = { stream: "Stream", save: "Save", full: "Full" };

const DESCRIPTION: Record<AudioMode, string> = {
  stream: "listen only, audio isn't kept",
  save: "keeps audio, 15 min ahead",
  full: "generates the whole book",
};

export const AUDIO_MODE_CAPTION: Record<AudioMode, string> = {
  stream: "Stream — listen only, audio isn't kept · 15 min ahead",
  save: "Save — audio is kept · 15 min ahead",
  full: "Full — generating the whole book (speed per Settings → Performance)",
};

export const AUDIO_MODE_CAPTION_MS = 2500;

export function audioModeTitle(mode: AudioMode): string {
  return `Audio: ${LABEL[mode]} — ${DESCRIPTION[mode]}. Click for ${LABEL[NEXT[mode]]}`;
}

export interface AudioModeToggle {
  mode: AudioMode;
  cycle: () => void;
  /** Transient line shown under the top bar; `null` when nothing to say. */
  caption: { text: string; error: boolean } | null;
}

/** State + behaviour for the toggle: optimistic cycle, revert + error
 * caption on failure, otherwise a ~2.5 s caption describing the new mode. */
export function useAudioModeToggle(docId: string | null, mode: AudioMode | undefined): AudioModeToggle | null {
  const setAudioMode = useReaderStore((s) => s.setAudioMode);
  const [caption, setCaption] = useState<AudioModeToggle["caption"]>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const show = useCallback((next: AudioModeToggle["caption"]) => {
    if (timer.current) clearTimeout(timer.current);
    setCaption(next);
    timer.current = next ? setTimeout(() => setCaption(null), AUDIO_MODE_CAPTION_MS) : null;
  }, []);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  // A different book: drop the previous one's caption.
  useEffect(() => {
    setCaption(null);
  }, [docId]);

  if (!docId || !mode) return null;
  const cycle = () => {
    const next = NEXT[mode];
    show({ text: AUDIO_MODE_CAPTION[next], error: false });
    setAudioMode(docId, next).catch(() => {
      show({ text: "Couldn't change the audio mode. Try again.", error: true });
    });
  };
  return { mode, cycle, caption };
}

export function AudioModeButton({ toggle }: { toggle: AudioModeToggle }) {
  const Icon = { stream: IconAudioStream, save: IconAudioSave, full: IconAudioFull }[toggle.mode];
  const title = audioModeTitle(toggle.mode);
  return (
    <button
      type="button"
      className="reader-icon-button reader-audio-mode-button"
      data-audio-mode={toggle.mode}
      aria-label={title}
      title={title}
      onClick={toggle.cycle}
    >
      <Icon />
    </button>
  );
}

export function AudioModeCaption({ caption }: { caption: AudioModeToggle["caption"] }) {
  if (!caption) return null;
  return (
    <div
      className={`reader-audio-caption${caption.error ? " error" : ""}`}
      role={caption.error ? "alert" : "status"}
    >
      {caption.text}
    </div>
  );
}
