import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Engine, GpuStatus, Settings } from "../api/types";
import { StatusBanner, gpuPressureText } from "./StatusBanner";

// Same `vi.hoisted` + mutable-fixture pattern `SettingsDialog.test.tsx`
// uses -- `StatusBanner` reads `settings`/`loadSettings` from
// `useReaderStore` (it does the app's first settings fetch), on top of the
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
    default_skip_references: true,
    vram_reserve_mb: 4096,
    // The generated Settings type requires the fields the api always
    // returns (see the defaults in apps/api/app/models.py).
    add_opened_files: false,
    skip_credits: true,
    start_at_body: true,
    auto_rewind: true,
    skip_back_s: 15,
    skip_forward_s: 30,
    opus_bitrate_kbps: 24,
    downloads_paused: false,
    keep_earlier_voices: true,
    organize_library: false,
    collection_folders: false,
    library_files: false,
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

  it("renders nothing when there are no notable engines", async () => {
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

  it("says that the book is still read when its voice can do that on the CPU", async () => {
    getGpuStatus.mockResolvedValue({ ...benignGpuStatus(), pressure: true, others_mb: 9000 });
    const kokoro = { id: "kokoro", display_name: "Kokoro", availability: "ready", reads_without_gpu: true } as Engine;
    const show = (engine: Engine) =>
      act(async () => {
        root.render(<StatusBanner engines={[engine]} activeEngineId="kokoro" />);
        await Promise.resolve();
        await Promise.resolve();
      });
    await show(kokoro);
    expect(container.textContent).toContain("9000 MB of VRAM. The book you listen to is read on the CPU meanwhile.");
    await show({ ...kokoro, reads_without_gpu: false });
    expect(container.textContent).not.toContain("on the CPU");
  });

  it("doesn't mention a voice that gets ready before anyone asked for it", async () => {
    const show = (ahead: boolean) =>
      act(async () => {
        const e = { id: "kokoro", display_name: "Kokoro", availability: "loading", ahead } as Engine;
        root.render(<StatusBanner engines={[e]} activeEngineId="kokoro" />);
      });
    await show(true);
    expect(container.textContent).toBe("");
    await show(false);
    expect(container.textContent).toContain("Kokoro");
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
              id: "fake-a",
              display_name: "Fake A",
              coresident: false,
              default_voice: "v1",
              availability: "idle",
              loaded: false,
              warm: false,
              device: "cuda",
              waiting_for_vram: "waiting for VRAM (need 3700 MB, 1200 MB free)",
              max_chars: 300,
              supports_speed: true,
              timing_source: "native",
              voices: [],
            },
          ]}
          activeEngineId="fake-a"
        />,
      );
    });

    expect(container.textContent).toContain("waiting for VRAM");
  });

  describe("gpuPressureText (#232)", () => {
    const gpu = (over: Partial<GpuStatus>): GpuStatus => ({ ...benignGpuStatus(), pressure: true, ...over });

    it("names the setting when it is more than the card has", () => {
      expect(gpuPressureText(gpu({ total_mb: 20480, reserve_mb: 24000, others_mb: 882 }))).toBe(
        "Synthesis paused — Video memory to keep free (23.4 GB) is more than this card has (20.0 GB). Lower it in Settings > Performance.",
      );
    });

    it("names the setting when other apps use less than it keeps free", () => {
      expect(gpuPressureText(gpu({ total_mb: 20480, reserve_mb: 12288, others_mb: 9216 }))).toBe(
        "Synthesis paused — Video memory to keep free (12.0 GB) and other apps (9.0 GB) leave too little of this card's 20.0 GB. Lower it in Settings > Performance.",
      );
    });

    it("blames other apps when they use more than is kept free", () => {
      expect(gpuPressureText(gpu({ reserve_mb: 4000, others_mb: 17000 }))).toBe(
        "Synthesis paused — other apps are using 17000 MB of VRAM",
      );
    });

    it("without numbers, says only that there isn't enough", () => {
      expect(gpuPressureText(null)).toBe("Synthesis paused — not enough free VRAM");
    });
  });
});
