/** The "Aa" button in the reader's top bar and its popover: font, size,
 * spacing and width of the text, and how the spoken text is highlighted.
 * Everything applies at once, to every book (see `store/reading.ts`). */

import {
  isDefaultReading,
  SIZE_MAX,
  SIZE_MIN,
  SIZE_STEP,
  useReadingStore,
  type ReadingSettings,
} from "../store/reading";
import { Button, IconButton, Popover, SegmentedControl, Switch, useDropdown } from "../ui";

/** `pages`: a PDF's own pages are shown, so only the sentence highlight
 * applies; what is about the text is left out. */
export function ReadingSettingsMenu({ pages = false }: { pages?: boolean }) {
  const reading = useReadingStore((s) => s.reading);
  const setReading = useReadingStore((s) => s.setReading);
  const resetReading = useReadingStore((s) => s.resetReading);
  const menu = useDropdown<HTMLDivElement>();
  const { open } = menu;

  const choice = <K extends "font" | "spacing" | "width" | "strength">(
    key: K,
    label: string,
    options: Array<[ReadingSettings[K], string]>,
    disabled = false,
  ) => (
    <div className="reading-settings-row">
      <span className="reading-settings-label">{label}</span>
      <SegmentedControl
        size="sm"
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
    <div className="chapters-menu" ref={menu.wrapRef}>
      <IconButton
        ref={menu.triggerRef}
        className="reader-icon-button reading-settings-button"
        label="Reading settings"
        title="Text and highlighting"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={menu.toggle}
      >
        <span className="reading-settings-aa" aria-hidden="true">Aa</span>
      </IconButton>
      {open && (
        <Popover className="chapters-menu-popover reading-settings" label="Reading settings" onClose={menu.close}>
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
                  <Button size="sm" className="reading-settings-step"
                    aria-label="Smaller text"
                    disabled={reading.size <= SIZE_MIN}
                    onClick={() => setReading({ size: Math.max(SIZE_MIN, reading.size - SIZE_STEP) })}
                  >
                    −
                  </Button>
                  <output className="tabular" aria-live="polite">
                    {reading.size}%
                  </output>
                  <Button size="sm" className="reading-settings-step"
                    aria-label="Larger text"
                    disabled={reading.size >= SIZE_MAX}
                    onClick={() => setReading({ size: Math.min(SIZE_MAX, reading.size + SIZE_STEP) })}
                  >
                    +
                  </Button>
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
          <Button
            size="sm"
            className="reading-settings-reset"
            disabled={isDefaultReading(reading)}
            onClick={resetReading}
          >
            Reset
          </Button>
        </Popover>
      )}
    </div>
  );
}
