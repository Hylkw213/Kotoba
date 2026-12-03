import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ComputeDeviceSetting } from "./ComputeDeviceSetting";
import type { ComputeBridge, ComputeInfo } from "../lib/desktop";

function bridge(info: Partial<ComputeInfo> = {}): ComputeBridge {
  const full: ComputeInfo = {
    choice: "auto",
    active: "rocm",
    overridden: false,
    choices: ["auto", "cpu", "rocm", "cuda"],
    hardware: { cuda: false, rocm: true },
    ...info,
  };
  return { get: vi.fn(async () => full), set: vi.fn(async () => true), restart: vi.fn(async () => true) };
}

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

async function mount(b: ComputeBridge) {
  await act(async () => {
    root.render(<ComputeDeviceSetting bridge={b} />);
  });
}

const select = () => container.querySelector<HTMLSelectElement>("#settings-compute-device")!;
const optionTexts = () => Array.from(select().options).map((o) => o.textContent);
const restartButton = () =>
  Array.from(container.querySelectorAll("button")).find((b) => b.textContent === "Restart now");

describe("ComputeDeviceSetting", () => {
  it("shows the saved choice, what's running, and marks missing GPUs", async () => {
    await mount(bridge());
    expect(select().value).toBe("auto");
    expect(container.textContent).toContain("Running on: AMD GPU (ROCm)");
    expect(optionTexts()).toEqual(["Automatic", "CPU", "AMD GPU (ROCm)", "NVIDIA GPU (CUDA), not found"]);
    expect(restartButton()).toBeUndefined();
  });

  it("saves a new choice and offers a restart", async () => {
    const b = bridge();
    await mount(b);
    await act(async () => {
      select().value = "cpu";
      select().dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(b.set).toHaveBeenCalledWith("cpu");
    expect(container.textContent).toContain("Applies after a restart.");
    await act(async () => {
      restartButton()!.click();
    });
    expect(b.restart).toHaveBeenCalled();
  });

  it("only offers what the platform supports", async () => {
    await mount(bridge({ choices: ["auto", "cpu"], active: "cpu" }));
    expect(optionTexts()).toEqual(["Automatic", "CPU"]);
    // Windows: no talk of an NVIDIA/AMD order it never uses.
    expect(container.textContent).toContain("On Windows, Kotoba runs on the CPU for now");
    expect(container.textContent).not.toContain("NVIDIA");
  });

  it("explains the GPU order where GPUs are offered", async () => {
    await mount(bridge());
    expect(container.textContent).toContain("Automatic uses an NVIDIA GPU if there is one, then an AMD GPU");
    expect(container.textContent).not.toContain("On Windows");
  });

  it("says why it's on the CPU when the picked GPU wasn't found", async () => {
    await mount(bridge({ choice: "cuda", active: "cpu", fallbackFrom: "cuda" }));
    expect(container.textContent).toContain("Running on: CPU (no NVIDIA GPU (CUDA) found)");
  });

  it("says when KOTOBA_FLAVOR overrides the setting", async () => {
    await mount(bridge({ overridden: true }));
    expect(container.textContent).toContain("overrides this setting");
  });
});
