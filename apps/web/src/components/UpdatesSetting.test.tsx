// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AvailableUpdate, UpdatesBridge, UpdatesState } from "../lib/desktop";
import { UpdatesSetting } from "./UpdatesSetting";
import { UpdateToast } from "./UpdateToast";

const BASE: UpdatesState = { currentVersion: "0.2.0", weekly: false, checkedAt: null, available: null, packageManager: null };
const NEW: AvailableUpdate = { version: "0.3.0", url: "https://github.com/Hylkw213/Kotoba/releases/tag/v0.3.0", notes: "• A thing" };

let container: HTMLDivElement;
let root: Root;
let found: ((u: AvailableUpdate) => void) | null;

function bridge(over: Partial<UpdatesBridge> = {}): UpdatesBridge {
  return {
    get: vi.fn(async () => BASE),
    check: vi.fn(async () => ({ ...BASE, checkedAt: 1, available: NEW })),
    setWeekly: vi.fn(async (on: boolean) => ({ ...BASE, weekly: on })),
    onFound: (cb) => {
      found = cb;
      return () => (found = null);
    },
    ...over,
  };
}

async function show(node: React.ReactNode) {
  await act(async () => root.render(node));
}
const button = () => container.querySelector<HTMLButtonElement>("button")!;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  delete window.kotobaDesktop;
});

describe("UpdatesSetting", () => {
  it("checks only when asked, then shows the notes and a download link", async () => {
    const b = bridge();
    await show(<UpdatesSetting bridge={b} />);
    expect(b.check).not.toHaveBeenCalled();
    expect(container.querySelector<HTMLInputElement>("#settings-updates-weekly")!.checked).toBe(false);

    await act(async () => button().click());
    expect(container.textContent).toContain("Kotoba 0.3.0 is available");
    expect(container.textContent).toContain("A thing");
    const link = container.querySelector("a")!;
    expect(link.href).toBe(NEW.url);
    expect(link.target).toBe("_blank");
  });

  it("shows the friendly message when there's no connection", async () => {
    await show(<UpdatesSetting bridge={bridge({ check: async () => ({ error: "Couldn't reach GitHub." }) })} />);
    await act(async () => button().click());
    expect(container.querySelector('[role="alert"]')!.textContent).toBe("Couldn't reach GitHub.");
    expect(button().disabled).toBe(false);
  });

  it("points AUR users to their package manager", async () => {
    await show(<UpdatesSetting bridge={bridge({ get: async () => ({ ...BASE, available: NEW, packageManager: "aur" }) })} />);
    expect(container.textContent).toContain("kotoba-audiobooks-bin");
    expect(container.textContent).not.toContain("Download Kotoba");
  });

  it("turns the weekly check on", async () => {
    const b = bridge();
    await show(<UpdatesSetting bridge={b} />);
    await act(async () => container.querySelector<HTMLInputElement>("#settings-updates-weekly")!.click());
    expect(b.setWeekly).toHaveBeenCalledWith(true);
    expect(container.querySelector<HTMLInputElement>("#settings-updates-weekly")!.checked).toBe(true);
  });
});

describe("UpdateToast", () => {
  it("appears when a weekly check finds a version, and opens the notes", async () => {
    window.kotobaDesktop = { pickFolder: async () => null, updates: bridge() };
    const onView = vi.fn();
    await show(<UpdateToast onView={onView} />);
    expect(container.querySelector(".toast")).toBeNull();
    await act(async () => found!(NEW));
    expect(container.textContent).toContain("Kotoba 0.3.0 is available");
    await act(async () => button().click());
    expect(onView).toHaveBeenCalledOnce();
    expect(container.querySelector(".toast")).toBeNull();
  });
});
