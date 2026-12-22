import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { EnginePool, Settings } from "../api/types";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { EnginesButton, SLIDER_SAVE_MS, choiceFor } from "./EnginesButton";

function saver(parallel: number | null, save = vi.fn()): SettingsSaver {
  return {
    settings: { parallel_prepare: parallel, vram_reserve_mb: 4096 } as Settings,
    save,
    errorFor: () => null,
  };
}
const pool = { running: 3, ram_fits: 6 } as EnginePool;

describe("EnginesButton", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    window.localStorage.clear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.useRealTimers();
  });

  const render = (s: SettingsSaver) => act(async () => root.render(<EnginesButton saver={s} pool={pool} />));
  const open = () => act(async () => container.querySelector<HTMLButtonElement>(".queue-engines-button")!.click());
  const item = (name: string) =>
    [...container.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')].find((b) =>
      b.textContent!.startsWith(name),
    )!;

  it("says Auto is one engine while the speech engine runs on the CPU", async () => {
    await act(async () =>
      root.render(<EnginesButton saver={saver(null)} pool={{ ...pool, reason: "cpu" } as EnginePool} />),
    );
    await open();
    expect(item("Auto").textContent).toContain("runs on the CPU now, so this is one engine");
  });

  it("maps the setting to a choice", () => {
    expect(choiceFor(null)).toBe("auto");
    expect(choiceFor(1)).toBe("one");
    expect(choiceFor(5)).toBe("custom");
  });

  it("shows Auto with the kept-free video memory, and One saves 1 engine", async () => {
    const save = vi.fn();
    await render(saver(null, save));
    expect(container.querySelector(".queue-engines-button")!.textContent).toBe("Auto");
    await open();
    expect(item("Auto").getAttribute("aria-checked")).toBe("true");
    expect(item("Auto").textContent).toContain("keeps 4 GB for other apps");
    expect(container.querySelector('input[type="range"]')).toBeNull();
    await act(async () => item("One engine").click());
    expect(save).toHaveBeenCalledWith({ parallel_prepare: 1 });
    expect(container.querySelector('[role="menu"]')).toBeNull();
  });

  it("Choose a number saves the slider's number and the slider saves once it rests", async () => {
    vi.useFakeTimers();
    const save = vi.fn();
    await render(saver(null, save));
    await open();
    await act(async () => item("Choose a number").click());
    expect(save).toHaveBeenCalledWith({ parallel_prepare: 4 });

    await render(saver(4, save));
    const range = container.querySelector<HTMLInputElement>('input[type="range"]')!;
    expect(range.value).toBe("4");
    save.mockClear();
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => {
      setValue.call(range, "8");
      range.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(container.querySelector(".queue-engines-count")!.textContent).toBe("8 engines");
    expect(container.textContent).toContain("About 6 engines fit");
    expect(save).not.toHaveBeenCalled();
    await act(async () => vi.advanceTimersByTime(SLIDER_SAVE_MS));
    expect(save).toHaveBeenCalledWith({ parallel_prepare: 8 });
  });
});
