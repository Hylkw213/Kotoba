import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VoiceModel } from "../api/types";
import { VoiceModelsSetting } from "./VoiceModelsSetting";
import { visibleEngines } from "../store/models";

const store = vi.hoisted(() => ({
  models: [] as VoiceModel[],
  loaded: true,
  load: vi.fn(async () => {}),
  setEnabled: vi.fn(async () => {}),
  removeDownload: vi.fn(async () => {}),
}));
vi.mock("../store/models", async (orig) => ({
  ...(await orig<typeof import("../store/models")>()),
  useModelsStore: (selector: (s: typeof store) => unknown) => selector(store),
}));

function model(id: string, over: Partial<VoiceModel> = {}): VoiceModel {
  return {
    id, display_name: id, description: null, license: null, optional: id !== "kokoro", gpu_only: false, enabled: true,
    downloaded: true, state: "ready", progress: null, error: null, download_mb: 300, on_disk_mb: 290, device: "cpu",
    speed_x: 4, speed_measured: false, languages: ["en-US", "nl"], timing_source: "aligned", ...over,
  };
}

describe("VoiceModelsSetting", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    store.setEnabled.mockClear();
    store.removeDownload.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    root.unmount();
    container.remove();
  });

  const row = (id: string) => container.querySelector(`[data-model="${id}"]`)!;
  const button = (id: string, text: string) =>
    [...row(id).querySelectorAll("button")].find((b) => b.textContent === text) as HTMLButtonElement | undefined;

  it("says when it is installing what the model needs, before the model's own download (ADR 43)", () => {
    store.models = [model("kitten", { state: "downloading", downloaded: false, progress: { stage: "installing", pct: 42 } })];
    act(() => root.render(<VoiceModelsSetting />));
    expect(row("kitten").textContent).toContain("Installing what it needs… 42%");
    expect(row("kitten").querySelector('[role="progressbar"]')!.getAttribute("aria-valuenow")).toBe("42");
  });

  it("offers download, shows progress, and lists a model this computer can't run, with the reason", async () => {
    store.models = [
      model("kokoro"),
      model("kitten", { enabled: false, downloaded: false, state: "off" }),
      model("zonos", { state: "downloading", downloaded: false, progress: { stage: "downloading", pct: 42 } }),
      model("voxcpm", { enabled: false, downloaded: false, state: "unavailable", unavailable: "needs_gpu" }),
    ];
    act(() => root.render(<VoiceModelsSetting />));
    expect(row("kokoro").textContent).toContain("Always on");
    expect(row("kokoro").querySelector("button")).toBeNull();
    expect(row("kitten").textContent).toContain("300 MB download");
    expect(row("zonos").textContent).toContain("Downloading… 42%");
    expect(button("zonos", "Cancel")).toBeTruthy();
    expect(row("voxcpm").textContent).toContain("Not available");
    expect(row("voxcpm").textContent).toContain("Needs a graphics card");
    expect(row("voxcpm").querySelector("button")).toBeNull();
    await act(async () => button("kitten", "Download")!.click());
    expect(store.setEnabled).toHaveBeenCalledWith("kitten", true);
  });

  it("removes a download only after confirming", async () => {
    store.models = [model("kokoro"), model("kitten")];
    act(() => root.render(<VoiceModelsSetting />));
    act(() => button("kitten", "Remove download")!.click());
    expect(store.removeDownload).not.toHaveBeenCalled();
    await act(async () => button("kitten", "Delete")!.click());
    expect(store.removeDownload).toHaveBeenCalledWith("kitten");
  });

  it("hides engines whose model is off from voice pickers", () => {
    const engines = [{ id: "kokoro" }, { id: "kitten" }, { id: "zonos" }] as never[];
    const shown = visibleEngines(engines, [model("kokoro"), model("kitten", { enabled: false }), model("zonos")]);
    expect(shown.map((e: { id: string }) => e.id)).toEqual(["kokoro", "zonos"]);
  });
});
