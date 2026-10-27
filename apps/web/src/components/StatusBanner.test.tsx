import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GpuStatus, Settings } from "../api/types";
import { StatusBanner } from "./StatusBanner";

// Same `vi.hoisted` + mutable-fixture pattern `SettingsDialog.test.tsx`
// uses -- `StatusBanner` reads `settings`/`loadSettings`/`saveSettings`
// from `useReaderStore` for the gpu_mode="paused" notice, on top of the
// `engines`/`activeEngineId` it already took as props.
const state = vi.hoisted(() => ({
  settings: null as Settings | null,
  loadSettings: vi.fn(),
  saveSettings: vi.fn(),
}));

vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof state) => unknown) => selector(state),
}));

// `StatusBanner` also polls `GET /api/gpu` (via `api.getGpuStatus`) for the
// VRAM-pressure sticky notice -- defaults to a benign, already-resolved
// "no pressure" status so every pre-existing test above is unaffected
// regardless of exactly when the poll's microtask gets flushed; tests that
// care about pressure override this per-case.
function benignGpuStatus(): GpuStatus {
  return { available: true, total_mb: 20000, used_mb: 5000, budget_mb: 16000, reserve_mb: 4000, others_mb: 1000, engines: {}, pressure: false };
}
const getGpuStatus = vi.fn(async () => benignGpuStatus());
vi.mock("../api/client", () => ({
  getGpuStatus: () => getGpuStatus(),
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

describe("StatusBanner", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    state.settings = baseSettings();
    state.loadSettings = vi.fn();
    state.saveSettings = vi.fn(async () => baseSettings());
    getGpuStatus.mockReset();
    getGpuStatus.mockImplementation(async () => benignGpuStatus());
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

  it("renders nothing when there are no notable engines and gpu_mode is full", async () => {
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
    });
    expect(container.querySelector(".status-banner")).toBeFalsy();
  });

  it("fetches settings on mount when the store hasn't loaded them yet", async () => {
    state.settings = null;
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
    });
    expect(state.loadSettings).toHaveBeenCalledTimes(1);
  });

  it("shows a sticky paused notice with a Resume button when gpu_mode is paused", async () => {
    state.settings = { ...baseSettings(), gpu_mode: "paused" };
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
    });

    const notice = container.querySelector(".gpu-paused-notice");
    expect(notice?.textContent).toContain("Synthesis paused — GPU free for other apps");
    expect(notice?.querySelector(".gpu-paused-resume")).toBeTruthy();
  });

  it("the paused notice's text gets a wrap-enabling class distinct from the truncating per-engine strip", async () => {
    state.settings = { ...baseSettings(), gpu_mode: "paused" };
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
    });

    // .status-banner-text alone is styled `white-space: nowrap` + ellipsis
    // (correct for the per-engine reason strip, which has a `title`
    // fallback) -- the paused notice has no such fallback and must wrap,
    // so its text span needs the `gpu-paused-text` override class too.
    const noticeText = container.querySelector(".gpu-paused-notice .status-banner-text");
    expect(noticeText?.classList.contains("gpu-paused-text")).toBe(true);
  });

  it("Resume calls saveSettings with gpu_mode=balanced and the notice disappears once it resolves", async () => {
    state.settings = { ...baseSettings(), gpu_mode: "paused" };
    state.saveSettings = vi.fn(async (update: { gpu_mode?: string }) => {
      state.settings = { ...state.settings!, gpu_mode: (update.gpu_mode as "balanced") ?? state.settings!.gpu_mode };
      return state.settings;
    });
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
    });

    const resumeButton = container.querySelector(".gpu-paused-resume") as HTMLButtonElement;
    await act(async () => {
      resumeButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(state.saveSettings).toHaveBeenCalledWith({ gpu_mode: "balanced" });
    expect(container.querySelector(".gpu-paused-notice")).toBeFalsy();
  });

  it("dismissing the paused notice hides it without changing gpu_mode", async () => {
    state.settings = { ...baseSettings(), gpu_mode: "paused" };
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
    });

    const dismissButton = container.querySelector(
      '[aria-label="Dismiss GPU-paused notice"]',
    ) as HTMLButtonElement;
    await act(async () => {
      dismissButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });

    expect(container.querySelector(".gpu-paused-notice")).toBeFalsy();
    expect(state.saveSettings).not.toHaveBeenCalled();
  });

  it("shows a sticky VRAM-pressure notice once GET /api/gpu reports pressure=true", async () => {
    getGpuStatus.mockImplementation(async () => ({ ...benignGpuStatus(), pressure: true, others_mb: 17000 }));
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
      await Promise.resolve();
      await Promise.resolve();
    });

    const notice = container.querySelector(".gpu-pressure-notice");
    expect(notice?.textContent).toContain("17000 MB");
  });

  it("dismissing the VRAM-pressure notice hides it", async () => {
    getGpuStatus.mockImplementation(async () => ({ ...benignGpuStatus(), pressure: true }));
    await act(async () => {
      root.render(<StatusBanner engines={[]} activeEngineId={null} />);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(container.querySelector(".gpu-pressure-notice")).toBeTruthy();

    const dismissButton = container.querySelector(
      '[aria-label="Dismiss VRAM-pressure notice"]',
    ) as HTMLButtonElement;
    await act(async () => {
      dismissButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(container.querySelector(".gpu-pressure-notice")).toBeFalsy();
  });

  it("an engine waiting for VRAM shows up in the banner with its reason", async () => {
    await act(async () => {
      root.render(
        <StatusBanner
          engines={[
            {
              id: "chatterbox",
              display_name: "Chatterbox",
              coresident: false,
              default_voice: "v1",
              availability: "idle",
              loaded: false,
              warm: false,
              device: "cuda",
              waiting_for_vram: "waiting for VRAM (need 3700 MB, 1200 MB free)",
              max_chars: 300,
              supports_speed: true,
              timing_source: "aligned",
              voice_kind: "reference",
              voices: [],
            },
          ]}
          activeEngineId="chatterbox"
        />,
      );
    });

    expect(container.textContent).toContain("waiting for VRAM");
  });
});
