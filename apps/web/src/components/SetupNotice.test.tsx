import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SetupStatus } from "../lib/desktop";
import { useSetupStore } from "../store/setup";
import { SetupNotice } from "./SetupNotice";

let container: HTMLDivElement;
let root: Root;
const action = vi.fn();

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  action.mockReset();
  window.kotobaDesktop = { pickFolder: async () => null, setup: { get: vi.fn(), onStatus: vi.fn(), action } };
  useSetupStore.setState(useSetupStore.getInitialState());
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => root.render(<SetupNotice />));
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  delete window.kotobaDesktop;
});

const say = (status: SetupStatus) => act(() => useSetupStore.setState({ status }));
const click = (label: string) =>
  act(() => [...container.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === label)!.click());

it("says how far the voice is, and that books can be read", () => {
  expect(container.innerHTML).toBe("");
  say({ phase: "progress", stage: "voice", fraction: 0.459, text: "Downloading torch…", detail: "90 MB of 200 MB · 20 MB/s · about 2 min left" });
  expect(container.textContent).toBe("Downloading the voice that reads aloud, 45%, about 2 min left. You can read your books meanwhile.");
  say({ phase: "progress", stage: "voice", fraction: 0.5, returning: true });
  expect(container.textContent).toBe("Updating the voice, 50%. You can read your books meanwhile.");
  say({ phase: "ready" });
  expect(container.innerHTML).toBe("");
});

it("stays closed, but comes back for a failure", () => {
  say({ phase: "progress", stage: "voice", fraction: 0.1 });
  click("Hide this");
  say({ phase: "progress", stage: "voice", fraction: 0.2 });
  expect(container.innerHTML).toBe("");
  say({ phase: "error", stage: "voice", text: "No internet connection", advice: "Retry later.", details: "os error 101", retrying: true });
  expect(container.textContent).toContain("no internet connection. Kotoba tries again by itself.");
  expect(container.querySelector("pre")?.textContent).toBe("os error 101");
  click("Retry");
  expect(action).toHaveBeenCalledWith("retry", undefined);
  say({ phase: "error", stage: "voice", text: "The disk is full", advice: "Free up space, then Retry." });
  expect(container.textContent).toContain("but you can read your books. Free up space, then Retry.");
});

it("names a missing program with the command that installs it, whatever else is going on", () => {
  const programs = { text: "Kotoba needs ffmpeg", detail: "Install it with the command below.", command: "sudo pacman -S ffmpeg" };
  say({ phase: "ready", programs });
  click("Copy");
  expect(action).toHaveBeenCalledWith("copy", "sudo pacman -S ffmpeg");
  click("Hide this");
  expect(container.innerHTML).toBe("");
});

it("leaves it to the dialog when nothing works meanwhile (Windows)", () => {
  say({ phase: "progress", blocking: true, fraction: 0.5 });
  expect(container.innerHTML).toBe("");
});
