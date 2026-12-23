import { useCallback, useEffect, useRef, useState } from "react";
import type { AudioMode } from "../api/types";
import { useReaderStore } from "../store/reader";
import { ErrorText, IconButton, Menu, MenuItem, useDropdown } from "../ui";
import { IconAudioFull, IconAudioSave, IconAudioStream } from "../ui/icons";

/** Per-book audio mode (ADR 0033): the reader top-bar icon opens a menu with
 * stream / save / full. Opening it never changes the mode. */
const MODES: AudioMode[] = ["stream", "save", "full"];

const LABEL: Record<AudioMode, string> = { stream: "Stream", save: "Save", full: "Full" };

const MENU_DESCRIPTION: Record<AudioMode, string> = {
  stream: "Listen only: stays 15 min ahead. This book's audio is deleted when you leave it.",
  save: "Keeps audio: stays 15 min ahead.",
  full: "Prepares the whole book (speed per Settings → Performance).",
};

export const AUDIO_MODE_CAPTION: Record<AudioMode, string> = {
  stream: "Stream — listen only, audio isn't kept · 15 min ahead",
  save: "Save — audio is kept · 15 min ahead",
  full: "Full — preparing the whole book (speed per Settings → Performance)",
};

export const AUDIO_MODE_CAPTION_MS = 2500;

/** What the mode does to this book's audio, for the button's name. */
const STATE: Record<AudioMode, string> = {
  stream: "Audio isn't kept",
  save: "Audio is kept",
  full: "Preparing the whole book",
};

/** The button's name says what happens to the audio now, and that it opens
 * the choice; "Audio mode: Save" alone didn't say what it does. */
export function audioModeTitle(mode: AudioMode): string {
  return `${STATE[mode]} (${LABEL[mode]}) — change what happens to this book's audio`;
}

export interface AudioModeToggle {
  mode: AudioMode;
  /** Apply a mode (no-op, no caption, when it is already current). */
  select: (next: AudioMode) => void;
  /** Transient line shown under the top bar; `null` when nothing to say. */
  caption: { text: string; error: boolean } | null;
}

/** State + behaviour for the toggle: optimistic change, revert + error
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
  const select = (next: AudioMode) => {
    if (next === mode) return;
    show({ text: AUDIO_MODE_CAPTION[next], error: false });
    setAudioMode(docId, next).catch(() => {
      show({ text: "Couldn't change the audio mode. Try again.", error: true });
    });
  };
  return { mode, select, caption };
}

const ICONS = { stream: IconAudioStream, save: IconAudioSave, full: IconAudioFull };

export function AudioModeButton({ toggle }: { toggle: AudioModeToggle }) {
  const menu = useDropdown();
  const Icon = ICONS[toggle.mode];
  const label = audioModeTitle(toggle.mode);

  return (
    <span className="reader-audio-mode" ref={menu.wrapRef}>
      <IconButton
        ref={menu.triggerRef}
        className="reader-icon-button reader-audio-mode-button"
        data-audio-mode={toggle.mode}
        label={label}
        title={label}
        {...menu.triggerProps}
      >
        <Icon />
      </IconButton>
      {menu.open && (
        <Menu className="reader-audio-mode-menu" label="Audio mode" onClose={menu.close}>
          {MODES.map((m) => {
            const ItemIcon = ICONS[m];
            return (
              <MenuItem
                key={m}
                icon={<ItemIcon />}
                description={MENU_DESCRIPTION[m]}
                checked={m === toggle.mode}
                onSelect={() => {
                  toggle.select(m);
                  menu.close(true);
                }}
              >
                {LABEL[m]}
              </MenuItem>
            );
          })}
        </Menu>
      )}
    </span>
  );
}

export function AudioModeCaption({ caption }: { caption: AudioModeToggle["caption"] }) {
  if (!caption) return null;
  return (
    <div
      className="reader-audio-caption"
      role={caption.error ? "alert" : "status"}
    >
      {caption.error ? <ErrorText as="span" role="note">{caption.text}</ErrorText> : caption.text}
    </div>
  );
}
