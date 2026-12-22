import { useCallback, useEffect, useRef, useState } from "react";
import type { EnginePool } from "../api/types";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { MAX_ENGINES, engines } from "./enginePool";
import { IconEnginesAuto, IconEnginesCustom, IconEnginesOne } from "./icons";
import { Button, Menu, MenuItem, Popover, useDropdown } from "../ui";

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
  const menu = useDropdown();
  const { open, close, wrapRef } = menu;
  const [count, setCount] = useState(() => (choice === "custom" ? (setting as number) : lastCustom(pool)));
  const sliderRef = useRef<HTMLInputElement>(null);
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

  // Tab past the list closes it, unless the slider under it comes next.
  const closeFromMenu = (refocus: boolean) => {
    if (refocus || !wrapRef.current?.querySelector(".queue-engines-slider")) close(refocus);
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
        ref={menu.triggerRef}
        className="dl-ghost queue-engines-button"
        aria-label={label}
        title={label}
        {...menu.triggerProps}
      >
        <Icon />
        {shown}
      </Button>
      {open && (
        <Popover className="queue-engines-pop" label="Engines per book" onClose={close}>
          <Menu inline className="queue-engines-menu" label="Engines per book" onClose={closeFromMenu}>
            {CHOICES.map((c) => {
              const ItemIcon = ICONS[c];
              return (
                <MenuItem key={c} icon={<ItemIcon />} description={description[c]} checked={c === choice} onSelect={() => pick(c)}>
                  {LABEL[c]}
                </MenuItem>
              );
            })}
          </Menu>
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
        </Popover>
      )}
    </span>
  );
}
