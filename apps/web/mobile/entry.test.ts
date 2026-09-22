import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MOBILE_SHELL_STORAGE_KEY } from "./offline/protocol";

/**
 * `decideShell`/`readPersistedShellChoice`/`persistShellChoice` are pure
 * (or thin-shell) logic that predates this unit and isn't part of what
 * M7.5 owns in `entry.ts` -- this file only covers the two things THIS
 * unit changed: `selectShell` now (a) mounts the offer banner for the
 * "offer" decision instead of silently doing nothing, and (b) mounts the
 * real `MobileApp` shell (via `main-mobile.tsx`) instead of the retired
 * placeholder for the "mobile" decision. `main-mobile.tsx`'s own mount
 * functions are mocked so this file doesn't re-render `MobileApp`/the
 * offer banner themselves -- see `main-mobile.test.tsx` and
 * `shell/MobileApp.test.tsx` for that.
 */

const mountMobileShell = vi.fn();
const mountShellOfferBanner = vi.fn();
vi.mock("./main-mobile", () => ({
  mountMobileShell: (...args: unknown[]) => mountMobileShell(...args),
  mountShellOfferBanner: (...args: unknown[]) => mountShellOfferBanner(...args),
}));

import { selectShell } from "./entry";

function stubMatchMedia(overrides: Partial<Record<string, boolean>>): void {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: overrides[query] ?? false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia;
}

describe("selectShell", () => {
  let rootEl: HTMLDivElement;

  beforeEach(() => {
    rootEl = document.createElement("div");
    window.localStorage.clear();
    document.head.querySelectorAll('link[rel="manifest"]').forEach((el) => el.remove());
    mountMobileShell.mockReset();
    mountShellOfferBanner.mockReset();
  });

  afterEach(() => {
    window.localStorage.clear();
    document.head.querySelectorAll('link[rel="manifest"]').forEach((el) => el.remove());
  });

  it("mobile decision: injects the manifest link and mounts the real shell, returning true", () => {
    stubMatchMedia({ "(display-mode: standalone)": true });
    const took = selectShell(rootEl);
    expect(took).toBe(true);
    expect(mountMobileShell).toHaveBeenCalledWith(rootEl);
    expect(mountShellOfferBanner).not.toHaveBeenCalled();
    expect(document.head.querySelector('link[rel="manifest"][href="/manifest.webmanifest"]')).not.toBeNull();
  });

  it("offer decision: mounts the offer banner, does NOT inject the manifest, and returns false", () => {
    stubMatchMedia({ "(pointer: coarse)": true, "(max-width: 700px)": true });
    const took = selectShell(rootEl);
    expect(took).toBe(false);
    expect(mountShellOfferBanner).toHaveBeenCalledTimes(1);
    expect(mountMobileShell).not.toHaveBeenCalled();
    expect(document.head.querySelector('link[rel="manifest"]')).toBeNull();
  });

  it("desktop decision: mounts neither the shell nor the banner", () => {
    stubMatchMedia({});
    const took = selectShell(rootEl);
    expect(took).toBe(false);
    expect(mountMobileShell).not.toHaveBeenCalled();
    expect(mountShellOfferBanner).not.toHaveBeenCalled();
  });

  it("a persisted 'mobile' choice mounts the shell even on a wide/fine-pointer viewport", () => {
    window.localStorage.setItem(MOBILE_SHELL_STORAGE_KEY, "mobile");
    stubMatchMedia({});
    const took = selectShell(rootEl);
    expect(took).toBe(true);
    expect(mountMobileShell).toHaveBeenCalledWith(rootEl);
  });
});
