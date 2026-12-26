// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { parseReadingSettings, READING_DEFAULTS } from "./reading";

beforeEach(() => {
  localStorage.clear();
  vi.resetModules();
});

describe("reading settings", () => {
  it("falls back to the default for anything missing, unknown or broken", () => {
    expect(parseReadingSettings(null)).toEqual(READING_DEFAULTS);
    expect(parseReadingSettings("{oops")).toEqual(READING_DEFAULTS);
    expect(parseReadingSettings("null")).toEqual(READING_DEFAULTS);
    expect(parseReadingSettings('{"font":"comic","size":"big","width":"wide"}')).toEqual({
      ...READING_DEFAULTS,
      width: "wide",
    });
    expect(parseReadingSettings('{"size":900}').size).toBe(200);
    expect(parseReadingSettings('{"size":5}').size).toBe(80);
  });

  it("survives a restart, and Reset brings back the defaults", async () => {
    const first = await import("./reading");
    first.useReadingStore.getState().setReading({ size: 150, highlightWord: false });

    vi.resetModules();
    const second = await import("./reading");
    expect(second.useReadingStore.getState().reading).toEqual({ ...READING_DEFAULTS, size: 150, highlightWord: false });
    second.useReadingStore.getState().resetReading();

    vi.resetModules();
    const third = await import("./reading");
    expect(third.useReadingStore.getState().reading).toEqual(READING_DEFAULTS);
  });
});

describe("strong highlight", () => {
  const css = readFileSync(`${process.cwd()}/src/ui/tokens.css`, "utf8");
  const values = (name: string) => [...css.matchAll(new RegExp(`^\\s+--${name}: (#\\w{6});`, "gm"))].map((m) => m[1]);
  const luminance = (hex: string) => {
    const [r, g, b] = [1, 3, 5]
      .map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const contrast = (a: string, b: string) => {
    const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
    return (x + 0.05) / (y + 0.05);
  };

  it.each([
    ["light", 0],
    ["dark", 1],
  ])("stands out from the page by 3:1 and keeps its text readable (%s)", (_theme, i) => {
    const strong = values("highlight-strong")[i];
    expect(contrast(strong, values("bg")[i])).toBeGreaterThanOrEqual(3);
    expect(contrast(strong, values("text")[i])).toBeGreaterThanOrEqual(4.5);
  });
});
