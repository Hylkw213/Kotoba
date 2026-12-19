/** The "Aa" button in the reader's top bar and its popover: font, size,
 * spacing and width of the text, and how the spoken text is highlighted.
 * Everything applies at once, to every book (see `store/reading.ts`). */

import { useEffect, useRef, useState } from "react";
import {
  isDefaultReading,
  SIZE_MAX,
  SIZE_MIN,
  SIZE_STEP,
  useReadingStore,
  type ReadingSettings,
} from "../store/reading";
import { Segmented } from "./Segmented";
import { Switch } from "./SettingsDialog";

/** `pages`: a PDF's own pages are shown, so only the sentence highlight
 * applies; what is about the text is left out. */
export function ReadingSettingsMenu({ pages = false }: { pages?: boolean }) {
  const reading = useReadingStore((s) => s.reading);
  const setReading = useReadingStore((s) => s.setReading);
  const resetReading = useReadingStore((s) => s.resetReading);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open]);

  const choice = <K extends "font" | "spacing" | "width" | "strength">(
    key: K,
    label: string,
    options: Array<[ReadingSettings[K], string]>,
    disabled = false,
  ) => (
    <div className="reading-settings-row">
      <span className="reading-settings-label">{label}</span>
      <Segmented
        label={label}
        name={`reading-${key}`}
        value={reading[key]}
        options={options}
        disabled={disabled}
        onChange={(v) => setReading({ [key]: v } as Partial<ReadingSettings>)}
      />
    </div>
  );

  return (
    <div className="chapters-menu" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="reader-icon-button reading-settings-button"
        aria-label="Reading settings"
        title="Text and highlighting"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <span aria-hidden="true">Aa</span>
      </button>
      {open && (
        <div className="chapters-menu-popover reading-settings" role="dialog" aria-label="Reading settings">
          {!pages && (
            <>
              {choice("font", "Font", [
                ["serif", "Serif"],
                ["sans", "Sans"],
                ["dyslexic", "Dyslexia"],
              ])}
              <div className="reading-settings-row" role="group" aria-label="Text size">
                <span className="reading-settings-label">Size</span>
                <div className="reading-settings-size">
                  <button
                    type="button"
                    aria-label="Smaller text"
                    disabled={reading.size <= SIZE_MIN}
                    onClick={() => setReading({ size: Math.max(SIZE_MIN, reading.size - SIZE_STEP) })}
                  >
                    −
                  </button>
                  <output className="tabular" aria-live="polite">
                    {reading.size}%
                  </output>
                  <button
                    type="button"
                    aria-label="Larger text"
                    disabled={reading.size >= SIZE_MAX}
                    onClick={() => setReading({ size: Math.min(SIZE_MAX, reading.size + SIZE_STEP) })}
                  >
                    +
                  </button>
                </div>
              </div>
              {choice("spacing", "Line spacing", [
                ["compact", "Compact"],
                ["normal", "Normal"],
                ["open", "Open"],
              ])}
              {choice("width", "Width", [
                ["narrow", "Narrow"],
                ["normal", "Normal"],
                ["wide", "Wide"],
              ])}
              <hr />
            </>
          )}
          <div className="reading-settings-row">
            <label className="reading-settings-label" htmlFor="reading-highlight-sentence">
              Highlight sentence
            </label>
            <Switch
              id="reading-highlight-sentence"
              checked={reading.highlightSentence}
              onChange={(highlightSentence) => setReading({ highlightSentence })}
            />
          </div>
          {!pages && (
            <div className="reading-settings-row">
              <label className="reading-settings-label" htmlFor="reading-highlight-word">
                Highlight word
              </label>
              <Switch
                id="reading-highlight-word"
                checked={reading.highlightWord}
                onChange={(highlightWord) => setReading({ highlightWord })}
              />
            </div>
          )}
          {choice(
            "strength",
            "Strength",
            [
              ["subtle", "Subtle"],
              ["normal", "Normal"],
              ["strong", "Strong"],
            ],
            !reading.highlightSentence && (pages || !reading.highlightWord),
          )}
          <hr />
          <button
            type="button"
            className="reading-settings-reset"
            disabled={isDefaultReading(reading)}
            onClick={resetReading}
          >
            Reset
          </button>
        </div>
      )}
    </div>
  );
}
