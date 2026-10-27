import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Settings } from "../api/types";
import { GpuModeControl } from "./PlayerBar";

// Same `vi.hoisted` + mutable-fixture pattern `SettingsDialog.test.tsx`/
// `StatusBanner.test.tsx` use for `useReaderStore` -- `GpuModeControl`
// only reads `settings`/`loadSettings`/`saveSettings` (no `usePlayer()`),
// so it's testable standalone without the rest of `PlayerBar`'s
// `PlayerContext` dependency.
const state = vi.hoisted(() => ({
  settings: null as Settings | null,
  loadSettings: vi.fn(),
  saveSettings: vi.fn(),
}));

vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof state) => unknown) => selector(state),
}));

function baseSettings(): Settings {
  return {
    default_engine_id: "kokoro",
    default_voice_id: "af_heart",
    default_speed: 1.0,
    default_skip_captions: false,
    default_skip_footnotes: false,
    default_skip_tables: false,
    default_skip_front_matter: true,
    gpu_mode: "full",
    vram_reserve_mb: 4096,
  };
}

describe("GpuModeControl", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    state.settings = baseSettings();
    state.loadSettings = vi.fn();
    state.saveSettings = vi.fn(async () => baseSettings());
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("renders three pills, Full checked by default, each with a tooltip", async () => {
    await act(async () => {
      root.render(<GpuModeControl />);
    });

    const pills = Array.from(container.querySelectorAll<HTMLButtonElement>(".player-bar-gpu-pill"));
    expect(pills.map((p) => p.textContent)).toEqual(["Full", "Balanced", "Paused"]);
    expect(pills.every((p) => p.title.length > 0)).toBe(true);
    expect(pills[0].getAttribute("aria-checked")).toBe("true");
    expect(pills[0].className).toContain("active");
    expect(pills[1].getAttribute("aria-checked")).toBe("false");
  });

  it("fetches settings on mount when the store hasn't loaded them yet", async () => {
    state.settings = null;
    await act(async () => {
      root.render(<GpuModeControl />);
    });
    expect(state.loadSettings).toHaveBeenCalledTimes(1);
  });

  it("clicking a pill saves that mode via the shared settings slice", async () => {
    await act(async () => {
      root.render(<GpuModeControl />);
    });

    const pausedPill = Array.from(
      container.querySelectorAll<HTMLButtonElement>(".player-bar-gpu-pill"),
    ).find((p) => p.textContent === "Paused")!;
    await act(async () => {
      pausedPill.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(state.saveSettings).toHaveBeenCalledWith({ gpu_mode: "paused" });
  });

  it("clicking the already-active pill is a no-op", async () => {
    await act(async () => {
      root.render(<GpuModeControl />);
    });

    const fullPill = container.querySelector<HTMLButtonElement>(".player-bar-gpu-pill.gpu-mode-full")!;
    await act(async () => {
      fullPill.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });

    expect(state.saveSettings).not.toHaveBeenCalled();
  });

  it("reflects the current mode from the store (paused active, distinct class)", async () => {
    state.settings = { ...baseSettings(), gpu_mode: "paused" };
    await act(async () => {
      root.render(<GpuModeControl />);
    });

    const pausedPill = container.querySelector<HTMLButtonElement>(".player-bar-gpu-pill.gpu-mode-paused")!;
    expect(pausedPill.className).toContain("active");
    expect(pausedPill.getAttribute("aria-checked")).toBe("true");
  });
});
