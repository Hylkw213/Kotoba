import { useCallback, useEffect, useRef, useState } from "react";
import type { EnginePool } from "../api/types";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { MAX_ENGINES, engines } from "./enginePool";
import { IconCheck, IconEnginesAuto, IconEnginesCustom, IconEnginesOne } from "./icons";
import { Button } from "../ui";

/** The Queue page's engines-per-book choice (the `parallel_prepare`
 * setting, also in Settings > Performance): Auto fills the free video
 * memory, One runs a single engine, Custom always runs the number the
 * slider says. Built like the reader's audio mode menu. */
export type EnginesChoice = "auto" | "one" | "custom";

const CHOICES: EnginesChoice[] = ["auto", "one", "custom"];
const LABEL: Record<EnginesChoice, string> = { auto: "Auto", one: "One engine", custom: "Choose a number" };
const ICONS = { auto: IconEnginesAuto, one: IconEnginesOne, custom: IconEnginesCustom };

/** The slider's last number, so Custom comes back where it was left. */
const LAST_KEY = "kotoba.queue.customEngines";
/** How long the slider rests before the number is saved: every save
 * starts or stops engines. */
export const SLIDER_SAVE_MS = 500;
const SLIDER_MIN = 2;

export function choiceFor(setting: number | null | undefined): EnginesChoice {
  if (setting == null) return "auto";
  return setting <= 1 ? "one" : "custom";
}

function lastCustom(pool: EnginePool | null): number {
  const stored = Number(window.localStorage.getItem(LAST_KEY));
  if (Number.isInteger(stored) && stored >= SLIDER_MIN && stored <= MAX_ENGINES) return stored;
  return Math.min(MAX_ENGINES, Math.max(4, pool?.running ?? 0));
}

function gb(mb: number): string {
  return `${Math.round((mb / 1024) * 10) / 10} GB`;
}

export function EnginesButton({ saver, pool }: { saver: SettingsSaver; pool: EnginePool | null }) {
  const setting = saver.settings.parallel_prepare ?? null;
  const choice = choiceFor(setting);
  const [open, setOpen] = useState(false);
  const [count, setCount] = useState(() => (choice === "custom" ? (setting as number) : lastCustom(pool)));
  const wrapRef = useRef<HTMLSpanElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const sliderRef = useRef<HTMLInputElement>(null);
  const itemRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const { save } = saver;

  // The setting changed elsewhere (Settings, another window): follow it.
  useEffect(() => {
    if (choice === "custom" && !saveTimer.current) setCount(setting as number);
  }, [choice, setting]);

  const flush = useCallback(
    (n: number) => {
      if (saveTimer.current) clearTimeout(saveTimer.current);
      saveTimer.current = null;
      window.localStorage.setItem(LAST_KEY, String(n));
      save({ parallel_prepare: n });
    },
    [save],
  );

  useEffect(
    () => () => {
      if (saveTimer.current) clearTimeout(saveTimer.current);
    },
    [],
  );

  const close = useCallback((refocus: boolean) => {
    setOpen(false);
    if (refocus) buttonRef.current?.focus();
  }, []);

  useEffect(() => {
    if (open) itemRefs.current[CHOICES.indexOf(choice)]?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  const pick = (next: EnginesChoice) => {
    if (next === "custom") {
      if (choice !== "custom") flush(count);
      // Stay open: the slider under it is the point of this choice.
      requestAnimationFrame(() => sliderRef.current?.focus());
      return;
    }
    if (next !== choice) save({ parallel_prepare: next === "one" ? 1 : null });
    close(true);
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      close(true);
      return;
    }
    if (e.key === "Tab" && !wrapRef.current?.querySelector(".queue-engines-slider")) {
      setOpen(false);
      return;
    }
    const idx = itemRefs.current.findIndex((el) => el === document.activeElement);
    if (idx < 0) return; // the slider keeps its own arrow keys
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const step = e.key === "ArrowDown" ? 1 : -1;
      itemRefs.current[(idx + step + CHOICES.length) % CHOICES.length]?.focus();
    } else if (e.key === "Home" || e.key === "End") {
      e.preventDefault();
      itemRefs.current[e.key === "Home" ? 0 : CHOICES.length - 1]?.focus();
    }
  };

  const description: Record<EnginesChoice, string> = {
    auto:
      pool?.reason === "cpu"
        ? "Fills the free video memory. The speech engine runs on the CPU now, so this is one engine."
        : `Fills the free video memory and keeps ${gb(saver.settings.vram_reserve_mb)} for other apps.`,
    one: "Slowest. Leaves the graphics card nearly free.",
    custom: "Always this many while a book is prepared.",
  };

  const Icon = ICONS[choice];
  const shown = choice === "auto" ? "Auto" : engines(setting as number);
  const label = `Engines per book: ${shown} — change how many engines prepare books`;
  const ramFits = pool?.ram_fits ?? null;
  const error = saver.errorFor("parallel_prepare");
  // The useful part of 2-24 is small: stop the slider a little past what
  // fits in memory (at least 8), so each step is easy to hit.
  const sliderMax = Math.min(MAX_ENGINES, Math.max(count, 8, (ramFits ?? 10) + 2));

  return (
    <span className="queue-engines" ref={wrapRef}>
      <Button
        size="sm"
        ref={buttonRef}
        className="dl-ghost queue-engines-button"
        aria-label={label}
        title={label}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <Icon />
        {shown}
      </Button>
      {open && (
        <div className="reader-audio-mode-menu queue-engines-pop" onKeyDown={onKeyDown}>
          <div role="menu" aria-label="Engines per book" className="queue-engines-menu">
            {CHOICES.map((c, i) => {
              const ItemIcon = ICONS[c];
              const current = c === choice;
              return (
                <button
                  key={c}
                  ref={(el) => {
                    itemRefs.current[i] = el;
                  }}
                  type="button"
                  role="menuitemradio"
                  aria-checked={current}
                  className="reader-audio-mode-item"
                  onClick={() => pick(c)}
                >
                  <ItemIcon className="reader-audio-mode-item-icon" />
                  <span className="reader-audio-mode-item-text">
                    <span className="reader-audio-mode-item-name">{LABEL[c]}</span>
                    <span className="reader-audio-mode-item-desc">{description[c]}</span>
                  </span>
                  <span className="reader-audio-mode-item-check" aria-hidden="true">
                    {current && <IconCheck />}
                  </span>
                </button>
              );
            })}
          </div>
          {choice === "custom" && (
            <div className="queue-engines-slider">
              <div className="queue-engines-slider-row">
                <input
                  ref={sliderRef}
                  type="range"
                  className="queue-engines-range"
                  style={{ "--pct": `${((count - SLIDER_MIN) / (sliderMax - SLIDER_MIN)) * 100}%` } as React.CSSProperties}
                  min={SLIDER_MIN}
                  max={sliderMax}
                  step={1}
                  value={count}
                  aria-label="Engines per book"
                  aria-valuetext={engines(count)}
                  onChange={(e) => {
                    const n = Number(e.target.value);
                    setCount(n);
                    if (saveTimer.current) clearTimeout(saveTimer.current);
                    saveTimer.current = setTimeout(() => flush(n), SLIDER_SAVE_MS);
                  }}
                  onPointerUp={() => flush(count)}
                />
                <output className="queue-engines-count">{engines(count)}</output>
              </div>
              {ramFits != null && count > ramFits && (
                <p className="queue-engines-note">
                  About {engines(ramFits)} fit in this computer's memory; more may make it swap.
                </p>
              )}
            </div>
          )}
          {error && (
            <p className="queue-engines-note error" role="alert">
              {error}
            </p>
          )}
        </div>
      )}
    </span>
  );
}
