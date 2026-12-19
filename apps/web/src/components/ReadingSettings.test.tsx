// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { READING_DEFAULTS, useReadingStore } from "../store/reading";
import { AppearanceSetting } from "./AppearanceSetting";
import { ReadingSettingsMenu } from "./ReadingSettings";

let container: HTMLDivElement;
let root: Root;
const q = <T extends HTMLElement>(sel: string) => container.querySelector<T>(sel)!;
const click = (sel: string) => act(async () => q(sel).click());

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  localStorage.clear();
  useReadingStore.setState({ reading: READING_DEFAULTS });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("ReadingSettingsMenu", () => {
  beforeEach(async () => {
    await act(async () => root.render(<ReadingSettingsMenu />));
    await click(".reading-settings-button");
  });

  it("changes each setting, and Reset undoes them all", async () => {
    expect(q<HTMLButtonElement>(".reading-settings-reset").disabled).toBe(true);
    await click('input[name="reading-font"][value="dyslexic"]');
    await click('[aria-label="Larger text"]');
    await click('input[name="reading-width"][value="wide"]');
    await click("#reading-highlight-word");
    expect(useReadingStore.getState().reading).toEqual({
      ...READING_DEFAULTS,
      font: "dyslexic",
      size: 110,
      width: "wide",
      highlightWord: false,
    });
    await click(".reading-settings-reset");
    expect(useReadingStore.getState().reading).toEqual(READING_DEFAULTS);
  });

  it("stops at 80 and 200 %", async () => {
    await act(async () => useReadingStore.getState().setReading({ size: 200 }));
    expect(q<HTMLButtonElement>('[aria-label="Larger text"]').disabled).toBe(true);
    await act(async () => useReadingStore.getState().setReading({ size: 80 }));
    expect(q<HTMLButtonElement>('[aria-label="Smaller text"]').disabled).toBe(true);
  });

  it("offers only the sentence highlight for a PDF's own pages", async () => {
    await act(async () => root.render(<ReadingSettingsMenu pages />));
    expect(q('input[name="reading-font"]')).toBeNull();
    expect(q("#reading-highlight-word")).toBeNull();
    expect(q<HTMLInputElement>('input[name="reading-strength"]').disabled).toBe(false);
    await click("#reading-highlight-sentence");
    expect(q<HTMLInputElement>('input[name="reading-strength"]').disabled).toBe(true);
  });

  it("has no strength to choose with both highlights off", async () => {
    await click("#reading-highlight-sentence");
    await click("#reading-highlight-word");
    expect(q<HTMLInputElement>('input[name="reading-strength"]').disabled).toBe(true);
  });

  it("closes on Escape and gives the focus back", async () => {
    await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(container.querySelector(".reading-settings")).toBeNull();
    expect(document.activeElement).toBe(q(".reading-settings-button"));
  });
});

describe("AppearanceSetting", () => {
  it("shows the saved theme and sets another", async () => {
    const bridge = { get: vi.fn(async () => "light" as const), set: vi.fn(async (t: "system" | "light" | "dark") => t) };
    await act(async () => root.render(<AppearanceSetting bridge={bridge} />));
    expect(q<HTMLInputElement>('input[value="light"]').checked).toBe(true);
    await click('input[value="dark"]');
    expect(bridge.set).toHaveBeenCalledWith("dark");
    expect(q<HTMLInputElement>('input[value="dark"]').checked).toBe(true);
  });
});
