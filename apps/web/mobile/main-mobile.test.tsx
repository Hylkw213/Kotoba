import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MOBILE_SHELL_STORAGE_KEY } from "./offline/protocol";

/** `MobileApp` has its own full test suite (`shell/MobileApp.test.tsx`,
 * with its own store/SSE/register/matchMedia mocking); replaced here with
 * a light stand-in so this file only proves `mountMobileShell` wires it
 * up correctly (StrictMode, the right root element) -- not re-testing
 * its internals. */
vi.mock("./shell/MobileApp", () => ({
  MobileApp: () => <div data-testid="mobile-app-stand-in" />,
}));

import { mountMobileShell, mountShellOfferBanner } from "./main-mobile";

describe("mountMobileShell", () => {
  let rootEl: HTMLDivElement;

  beforeEach(() => {
    rootEl = document.createElement("div");
    rootEl.id = "root";
    document.body.appendChild(rootEl);
  });

  afterEach(() => {
    rootEl.remove();
  });

  it("mounts MobileApp into the given root element", async () => {
    await act(async () => {
      mountMobileShell(rootEl);
    });
    expect(rootEl.querySelector('[data-testid="mobile-app-stand-in"]')).not.toBeNull();
  });
});

describe("mountShellOfferBanner", () => {
  const HOST_ID = "kotoba-mobile-shell-offer";
  let reloadSpy: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    window.localStorage.clear();
    document.getElementById(HOST_ID)?.remove();
    // jsdom's `window.location.reload` is a non-configurable property in
    // this environment -- `vi.spyOn` (which needs to redefine the
    // descriptor) throws "Cannot redefine property". Replacing the whole
    // `location` object (writable/configurable both true by default on
    // `window`) sidesteps that; nothing here reads any other `location`
    // field, so a bare `{ ...window.location, reload }` stand-in is
    // enough.
    reloadSpy = vi.fn();
    Object.defineProperty(window, "location", {
      value: { ...window.location, reload: reloadSpy },
      writable: true,
      configurable: true,
    });
  });

  afterEach(() => {
    document.getElementById(HOST_ID)?.remove();
    window.localStorage.clear();
  });

  it("mounts a dismissible offer with a switch-to-mobile action", async () => {
    await act(async () => {
      mountShellOfferBanner();
    });
    const host = document.getElementById(HOST_ID);
    expect(host).not.toBeNull();
    expect(host!.querySelector(".mobile-shell-offer-switch")).not.toBeNull();
    expect(host!.querySelector(".mobile-shell-offer-dismiss")).not.toBeNull();
  });

  it("is idempotent -- calling it twice mounts exactly one host/banner", async () => {
    await act(async () => {
      mountShellOfferBanner();
    });
    await act(async () => {
      mountShellOfferBanner();
    });
    expect(document.querySelectorAll(`#${HOST_ID}`).length).toBe(1);
  });

  it("switching to mobile persists the choice via MOBILE_SHELL_STORAGE_KEY and reloads", async () => {
    await act(async () => {
      mountShellOfferBanner();
    });
    const switchButton = document.querySelector<HTMLButtonElement>(".mobile-shell-offer-switch")!;
    act(() => {
      switchButton.click();
    });
    expect(window.localStorage.getItem(MOBILE_SHELL_STORAGE_KEY)).toBe("mobile");
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });

  it("dismissing hides the banner WITHOUT persisting any choice or reloading", async () => {
    await act(async () => {
      mountShellOfferBanner();
    });
    const dismissButton = document.querySelector<HTMLButtonElement>(".mobile-shell-offer-dismiss")!;
    act(() => {
      dismissButton.click();
    });
    expect(document.querySelector(".mobile-shell-offer")).toBeNull();
    expect(window.localStorage.getItem(MOBILE_SHELL_STORAGE_KEY)).toBeNull();
    expect(reloadSpy).not.toHaveBeenCalled();
  });
});
