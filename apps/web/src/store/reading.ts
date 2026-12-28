import { create } from "zustand";

/** How the text looks in the reader, for every book (the "Aa" popover,
 * `ReadingSettings.tsx`). Kept in `localStorage` like the other display
 * preferences (`focusMode.ts`, `listenMode.ts`): it is read synchronously,
 * so a book never opens in the old look first. The defaults are the look
 * the reader has without any of this, see `.reader-column` in styles/readerText.css. */
export interface ReadingSettings {
  font: "serif" | "sans" | "dyslexic";
  /** Percent of the normal text size. */
  size: number;
  spacing: "compact" | "normal" | "open";
  width: "narrow" | "normal" | "wide";
  highlightSentence: boolean;
  highlightWord: boolean;
  strength: "subtle" | "normal" | "strong";
}

export const READING_DEFAULTS: ReadingSettings = {
  font: "serif",
  size: 100,
  spacing: "normal",
  width: "normal",
  highlightSentence: true,
  highlightWord: true,
  strength: "normal",
};

export const SIZE_MIN = 80;
export const SIZE_MAX = 200;
export const SIZE_STEP = 10;

const CHOICES = {
  font: ["serif", "sans", "dyslexic"],
  spacing: ["compact", "normal", "open"],
  width: ["narrow", "normal", "wide"],
  strength: ["subtle", "normal", "strong"],
} as const;

export const LINE_HEIGHT = { compact: 1.4, normal: 1.65, open: 2 } as const;
export const COLUMN_WIDTH = { narrow: "52ch", normal: "68ch", wide: "92ch" } as const;

const KEY = "reader.reading";

/** Whatever is stored, as valid settings: anything unknown is the default. */
export function parseReadingSettings(raw: string | null): ReadingSettings {
  let v: Record<string, unknown> = {};
  try {
    const parsed: unknown = JSON.parse(raw ?? "{}");
    if (parsed && typeof parsed === "object") v = parsed as Record<string, unknown>;
  } catch {
    // Not JSON: the defaults.
  }
  const choice = <K extends keyof typeof CHOICES>(key: K): ReadingSettings[K] =>
    ((CHOICES[key] as readonly unknown[]).includes(v[key]) ? v[key] : READING_DEFAULTS[key]) as ReadingSettings[K];
  const size = typeof v.size === "number" && Number.isFinite(v.size) ? Math.round(v.size) : READING_DEFAULTS.size;
  return {
    font: choice("font"),
    size: Math.min(SIZE_MAX, Math.max(SIZE_MIN, size)),
    spacing: choice("spacing"),
    width: choice("width"),
    highlightSentence: v.highlightSentence !== false,
    highlightWord: v.highlightWord !== false,
    strength: choice("strength"),
  };
}

function load(): ReadingSettings {
  try {
    return parseReadingSettings(window.localStorage.getItem(KEY));
  } catch {
    return READING_DEFAULTS;
  }
}

/** Changes exactly when the text has to be laid out again. */
export function layoutKey(s: ReadingSettings): string {
  return `${s.font}/${s.size}/${s.spacing}/${s.width}`;
}

export function isDefaultReading(s: ReadingSettings): boolean {
  return (Object.keys(READING_DEFAULTS) as Array<keyof ReadingSettings>).every((k) => s[k] === READING_DEFAULTS[k]);
}

interface ReadingState {
  reading: ReadingSettings;
  setReading: (patch: Partial<ReadingSettings>) => void;
  resetReading: () => void;
}

export const useReadingStore = create<ReadingState>((set, get) => {
  const save = (reading: ReadingSettings) => {
    set({ reading });
    try {
      window.localStorage.setItem(KEY, JSON.stringify(reading));
    } catch {
      // Blocked storage: the choice just won't survive a restart.
    }
  };
  return {
    reading: load(),
    setReading: (patch) => save({ ...get().reading, ...patch }),
    resetReading: () => save(READING_DEFAULTS),
  };
});
