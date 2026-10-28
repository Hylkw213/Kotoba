import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Engine } from "../api/types";
import { VoiceManager, percentages } from "./VoiceManager";

const state = vi.hoisted(() => ({
  engines: [] as Engine[],
  loadEngines: vi.fn(async () => {}),
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof state) => unknown) => selector(state),
}));

function engine(over: Partial<Engine> = {}): Engine {
  return {
    id: "kokoro",
    display_name: "Kokoro",
    coresident: true,
    default_voice: "af_heart",
    availability: "ready",
    loaded: true,
    warm: true,
    device: "cpu",
    max_chars: 300,
    supports_speed: true,
    timing_source: "native",
    voice_kind: "preset",
    supports_voice_management: true,
    supports_blends: true,
    voices: [
      { id: "af_heart", name: "Heart", language_label: "American English", installed: true, removable: false },
      { id: "af_bella", name: "Bella", language_label: "American English", installed: true, removable: true, size_bytes: 524288 },
      { id: "bf_alice", name: "Alice", language_label: "British English", installed: false, size_bytes: 524288 },
      { id: "af_blend_1", name: "Mix", installed: true, removable: true, blend: [{ voice: "af_heart", weight: 1 }] },
    ],
    ...over,
  };
}

const fetchMock = vi.fn();

describe("VoiceManager", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    state.engines = [engine()];
    state.loadEngines.mockClear();
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    root.unmount();
    container.remove();
    vi.unstubAllGlobals();
  });

  const q = (sel: string) => container.querySelector(sel) as HTMLElement;
  const click = (el: Element) =>
    act(async () => {
      el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
  const render = () => act(async () => root.render(<VoiceManager onClose={() => {}} />));
  const ok = (status: number, body?: unknown) => ({
    ok: status < 400,
    status,
    statusText: "x",
    json: async () => body,
    text: async () => (body === undefined ? "" : JSON.stringify(body)),
  });

  it("shows download for uninstalled, delete for removable, none for protected", async () => {
    await render();
    expect(q('[aria-label="Download Alice"]')).toBeTruthy();
    expect(q('[aria-label="Delete Bella"]')).toBeTruthy();
    expect(q('[aria-label="Delete Heart"]')).toBeNull();
    expect(q('[aria-label="Preview Alice"]')).toBeNull();
    expect(q('[aria-label="Preview Bella"]')).toBeTruthy();
    expect(container.textContent).toContain("British English");
    expect(container.textContent).toContain("512 KB");
  });

  it("installs a voice then refreshes engines", async () => {
    fetchMock.mockResolvedValue(ok(200, { id: "bf_alice", name: "Alice", installed: true }));
    await render();
    await click(q('[aria-label="Download Alice"]'));
    expect(fetchMock).toHaveBeenCalledWith("/api/engines/kokoro/voices/bf_alice/install", { method: "POST" });
    expect(state.loadEngines).toHaveBeenCalled();
  });

  it("deletes a voice and shows api errors inline", async () => {
    fetchMock.mockResolvedValue(ok(409, { detail: "default voice" }));
    await render();
    await click(q('[aria-label="Delete Bella"]'));
    expect(fetchMock.mock.calls[0][0]).toBe("/api/engines/kokoro/voices/af_bella");
    expect(fetchMock.mock.calls[0][1]).toEqual({ method: "DELETE" });
    expect(q('[role="alert"]').textContent).toBe("default voice");
    expect(state.loadEngines).not.toHaveBeenCalled();
  });

  it("creates a blend with live percentages", async () => {
    fetchMock.mockResolvedValue(ok(201, { id: "af_blend_2", name: "N" }));
    await render();
    const create = q(".blend-form-create") as HTMLButtonElement;
    expect(create.disabled).toBe(true);
    const name = q('[aria-label="Blend name"]') as HTMLInputElement;
    await act(async () => {
      const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      set.call(name, "Warm");
      name.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const pcts = () => Array.from(container.querySelectorAll('[data-testid="blend-pct"]')).map((e) => e.textContent);
    expect(pcts()).toEqual(["50%", "50%"]);
    const slider = q('[aria-label="Blend weight 1"]') as HTMLInputElement;
    await act(async () => {
      const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      set.call(slider, "75");
      slider.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(pcts()).toEqual(["60%", "40%"]);
    expect((q(".blend-form-create") as HTMLButtonElement).disabled).toBe(false);
    await click(q(".blend-form-create"));
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/engines/kokoro/voices/blends");
    expect(JSON.parse(init.body)).toEqual({
      name: "Warm",
      components: [
        { voice: "af_heart", weight: 75 },
        { voice: "af_bella", weight: 50 },
      ],
    });
  });

  it("hides blend UI when supports_blends is false and everything when unmanaged", async () => {
    state.engines = [engine({ supports_blends: false })];
    await render();
    expect(q(".blend-form")).toBeNull();
    expect(container.textContent).not.toContain("Blends");
    state.engines = [engine({ supports_voice_management: false })];
    await render();
    expect(container.textContent).toContain("No engine supports voice management");
  });

  it("percentages handles zero sums", () => {
    expect(percentages([0, 0])).toEqual([0, 0]);
    expect(percentages([1, 1, 2])).toEqual([25, 25, 50]);
  });
});
