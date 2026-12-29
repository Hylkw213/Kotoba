import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { GpuSetup } from "../lib/desktop";
import { GpuBanner } from "./GpuBanner";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
let tell: (g: GpuSetup | null) => void;
const compute = { startGpu: vi.fn(async () => {}), laterGpu: vi.fn(async () => {}), restart: vi.fn(async () => true) };
const card: GpuSetup = { name: "NVIDIA", gb: 8, offer: true, phase: "idle" };
const onSettings = vi.fn();

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  delete window.kotobaDesktop;
});

async function mount(gpu: GpuSetup | null) {
  window.kotobaDesktop = {
    pickFolder: async () => null,
    compute: { ...compute, get: async () => ({ gpu }), set: async () => true, onGpu: (cb: typeof tell) => ((tell = cb), () => {}) } as never,
  };
  await act(async () => root.render(<GpuBanner onSettings={onSettings} />));
}
const click = (label: string) =>
  act(() => [...container.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === label)!.click());

it("offers the graphics card, and takes no for an answer", async () => {
  await mount(card);
  expect(container.textContent).toContain("faster on your NVIDIA graphics card. It needs about 8 GB");
  click("Download");
  expect(compute.startGpu).toHaveBeenCalled();
  click("Not now");
  expect(compute.laterGpu).toHaveBeenCalled();
  act(() => tell({ ...card, offer: false }));
  expect(container.innerHTML).toBe("");
});

it("says how it goes; hidden, it comes back when it is ready or fails", async () => {
  await mount({ ...card, phase: "downloading", fraction: 0.129 });
  expect(container.textContent).toContain("12%");
  click("Hide this");
  act(() => tell({ ...card, phase: "downloading", fraction: 0.5 }));
  expect(container.innerHTML).toBe("");
  act(() => tell({ ...card, phase: "ready" }));
  click("Restart now");
  expect(compute.restart).toHaveBeenCalled();
  act(() => tell({ ...card, phase: "error", error: "x" }));
  click("Show");
  expect(onSettings).toHaveBeenCalled();
});

it("shows nothing without such a card, or in a browser", async () => {
  await mount(null);
  expect(container.innerHTML).toBe("");
  delete window.kotobaDesktop;
  act(() => root.unmount());
  root = createRoot(container);
  await act(async () => root.render(<GpuBanner onSettings={onSettings} />));
  expect(container.innerHTML).toBe("");
});
