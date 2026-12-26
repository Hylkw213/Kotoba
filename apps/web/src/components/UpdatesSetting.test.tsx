// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AvailableUpdate, InstallState, UpdatesBridge, UpdatesState } from "../lib/desktop";
import { UpdatesSetting } from "./UpdatesSetting";
import { UpdateToast } from "./UpdateToast";
import { useAvailableUpdate } from "./useAvailableUpdate";

const BASE: UpdatesState = { currentVersion: "0.2.0", weekly: false, checkedAt: null, available: null, packageManager: null };
const NEW: AvailableUpdate = { version: "0.3.0", url: "https://github.com/Hylkw213/Kotoba/releases/tag/v0.3.0", notes: "• A thing" };

let container: HTMLDivElement;
let root: Root;
let found: ((u: AvailableUpdate) => void) | null;
let installing: ((s: InstallState) => void) | null;

const IDLE: InstallState = { phase: "idle", version: null, received: 0, total: 0, error: null, code: null, kind: "appimage", self: true };
const SELF: UpdatesState = { ...BASE, available: NEW, install: IDLE };
const buttonNamed = (name: string) =>
  [...container.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === name);

function bridge(over: Partial<UpdatesBridge> = {}): UpdatesBridge {
  return {
    get: vi.fn(async () => BASE),
    check: vi.fn(async () => ({ ...BASE, checkedAt: 1, available: NEW })),
    setWeekly: vi.fn(async (on: boolean) => ({ ...BASE, weekly: on })),
    onFound: (cb) => {
      found = cb;
      return () => (found = null);
    },
    onInstall: (cb) => {
      installing = cb;
      return () => (installing = null);
    },
    install: vi.fn(async (version: string) => ({ ...IDLE, phase: "downloading" as const, version })),
    cancelInstall: vi.fn(async () => IDLE),
    restart: vi.fn(async () => true),
    setTestBuilds: vi.fn(async (on: boolean) => ({ ...BASE, testBuilds: on })),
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

  it("an AppImage or Windows install installs on a click: progress, then restart or later", async () => {
    const b = bridge({ get: async () => SELF });
    await show(<UpdatesSetting bridge={b} />);
    expect(b.install).not.toHaveBeenCalled();
    await act(async () => buttonNamed("Install Kotoba 0.3.0")!.click());
    expect(b.install).toHaveBeenCalledWith("0.3.0");

    await act(async () => installing!({ ...IDLE, phase: "downloading", version: "0.3.0", received: 45, total: 100 }));
    expect(container.querySelector('[role="progressbar"]')!.getAttribute("aria-valuenow")).toBe("45");
    await act(async () => buttonNamed("Cancel")!.click());
    expect(b.cancelInstall).toHaveBeenCalledOnce();

    await act(async () => installing!({ ...IDLE, phase: "ready", version: "0.3.0", received: 100, total: 100 }));
    await act(async () => buttonNamed("Restart to update")!.click());
    expect(b.restart).toHaveBeenCalledOnce();
    await act(async () => buttonNamed("Later")!.click());
    expect(container.textContent).toContain("starts the next time you open Kotoba");
    expect(buttonNamed("Restart to update")).toBeUndefined();
  });

  it("shows a failed download and offers to try again", async () => {
    const b = bridge({
      get: async () => ({ ...SELF, install: { ...IDLE, phase: "error", version: "0.3.0", error: "The download didn't match.", code: "mismatch" } }),
    });
    await show(<UpdatesSetting bridge={b} />);
    expect(container.querySelector('[role="alert"]')!.textContent).toBe("The download didn't match.");
    await act(async () => buttonNamed("Try again")!.click());
    expect(b.install).toHaveBeenCalledWith("0.3.0");
  });

  it("an AppImage in a folder Kotoba can't write to gets the download link", async () => {
    const error = "Kotoba can't write to /opt, so it can't replace itself there. Download the new version instead.";
    const b = bridge({ get: async () => ({ ...SELF, install: { ...IDLE, phase: "error", version: "0.3.0", error, code: "unwritable" } }) });
    await show(<UpdatesSetting bridge={b} />);
    expect(container.querySelector('[role="alert"]')!.textContent).toBe(error);
    expect(buttonNamed("Install Kotoba 0.3.0")).toBeUndefined();
    expect(container.querySelector("a")!.textContent).toBe("Download Kotoba 0.3.0 from GitHub");
  });

  it("a deb, pacman or tar.gz install keeps the link", async () => {
    for (const kind of ["deb", "tar.gz"] as const) {
      await show(<UpdatesSetting key={kind} bridge={bridge({ get: async () => ({ ...SELF, install: { ...IDLE, kind, self: false } }) })} />);
      expect(buttonNamed("Install Kotoba 0.3.0")).toBeUndefined();
      expect(container.querySelector("a")!.textContent).toBe("Download Kotoba 0.3.0 from GitHub");
    }
  });

  it("says that Windows may warn about the unsigned installer", async () => {
    await show(<UpdatesSetting bridge={bridge({ get: async () => ({ ...SELF, install: { ...IDLE, kind: "nsis" } }) })} />);
    expect(container.textContent).toContain("isn't signed yet");
  });

  it("test builds: hidden under Advanced, off, and turned on only after confirming", async () => {
    const newest: AvailableUpdate = { ...NEW, version: "0.3.0-dev.7", testBuild: true };
    const b = bridge({ check: vi.fn(async () => ({ ...BASE, testBuilds: true, checkedAt: 1, available: newest })) });
    await show(<UpdatesSetting bridge={b} />);
    const details = container.querySelector<HTMLDetailsElement>("details.settings-advanced")!;
    expect(details.open).toBe(false);
    const sw = () => container.querySelector<HTMLInputElement>("#settings-updates-test-builds")!;
    expect(sw().checked).toBe(false);

    await act(async () => sw().click());
    expect(b.setTestBuilds).not.toHaveBeenCalled();
    expect(container.textContent).toContain("can change your library's format");
    await act(async () => buttonNamed("Cancel")!.click());
    expect(b.setTestBuilds).not.toHaveBeenCalled();
    expect(sw().checked).toBe(false);

    await act(async () => sw().click());
    await act(async () => buttonNamed("Show test builds")!.click());
    expect(b.setTestBuilds).toHaveBeenCalledWith(true);
    expect(sw().checked).toBe(true);
    // The newest one shows at once, and the automatic check is a daily one.
    expect(b.check).toHaveBeenCalledOnce();
    expect(container.textContent).toContain("Test build 0.3.0-dev.7 is available");
    expect(container.textContent).toContain("Check once a day");

    // Off needs no confirming: it only hides them again.
    await act(async () => sw().click());
    expect(b.setTestBuilds).toHaveBeenLastCalledWith(false);
    expect(b.check).toHaveBeenCalledOnce();
  });

  it("marks a test build: the one offered and the one in use", async () => {
    const test: AvailableUpdate = { ...NEW, version: "0.3.0-dev.7", testBuild: true };
    await show(<UpdatesSetting bridge={bridge({ get: async () => ({ ...BASE, testBuilds: true, available: test }) })} />);
    expect(container.textContent).toContain("Test build 0.3.0-dev.7 is available");
    expect(container.textContent).toContain("Test build 0.3.0-dev.7"); // the group's title
    await show(<UpdatesSetting key="b" bridge={bridge({ get: async () => ({ ...BASE, currentVersion: "0.3.0-dev.7", isTestBuild: true }) })} />);
    expect(container.textContent).toContain("You have Kotoba 0.3.0-dev.7, a test build.");
  });

  it("an older desktop without test builds shows no Advanced part", async () => {
    await show(<UpdatesSetting bridge={bridge({ setTestBuilds: undefined })} />);
    expect(container.querySelector("details.settings-advanced")).toBeNull();
  });

  it("All versions only where Kotoba can install itself", async () => {
    const versions = vi.fn(async () => ({ versions: [], librarySchema: 44 }));
    await show(<UpdatesSetting bridge={bridge({ get: async () => ({ ...BASE, install: IDLE }), versions })} />);
    expect(container.querySelector("#settings-all-versions")).not.toBeNull();
    expect(versions).not.toHaveBeenCalled();
    await show(<UpdatesSetting key="deb" bridge={bridge({ get: async () => ({ ...BASE, install: { ...IDLE, kind: "deb", self: false } }), versions })} />);
    expect(container.querySelector("#settings-all-versions")).toBeNull();
  });

  it("turns the weekly check on", async () => {
    const b = bridge();
    await show(<UpdatesSetting bridge={b} />);
    await act(async () => container.querySelector<HTMLInputElement>("#settings-updates-weekly")!.click());
    expect(b.setWeekly).toHaveBeenCalledWith(true);
    expect(container.querySelector<HTMLInputElement>("#settings-updates-weekly")!.checked).toBe(true);
  });
});

describe("useAvailableUpdate", () => {
  function Probe() {
    return <p id="mark">{useAvailableUpdate() ?? "none"}</p>;
  }
  const mark = () => container.querySelector("#mark")!.textContent;

  it("knows an update found earlier or now, and forgets a skipped one", async () => {
    const skip = vi.fn(async (v: string | null) => ({ ...SELF, available: { ...NEW, skipped: v !== null } }));
    const b = bridge({ get: async () => SELF, skip });
    window.kotobaDesktop = { pickFolder: async () => null, updates: b };
    await show(<Probe />);
    expect(mark()).toBe("0.3.0");
    await act(async () => found!({ ...NEW, version: "0.4.0" }));
    expect(mark()).toBe("0.4.0");
    await show(<><Probe /><UpdatesSetting bridge={b} /></>);
    expect(mark()).toBe("0.3.0");
    await act(async () => buttonNamed("Skip this version")!.click());
    expect(skip).toHaveBeenLastCalledWith("0.3.0");
    expect(mark()).toBe("none");
    expect(container.textContent).toContain("You skipped this version");
    expect(buttonNamed("Install Kotoba 0.3.0")).toBeTruthy(); // still possible
    await act(async () => buttonNamed("Don't skip it")!.click());
    expect(skip).toHaveBeenLastCalledWith(null);
    expect(mark()).toBe("0.3.0");
    expect(b.check).not.toHaveBeenCalled();
  });
  it("is nothing for a version skipped earlier, or in a browser", async () => {
    await show(<Probe key="browser" />);
    expect(mark()).toBe("none");
    window.kotobaDesktop = { pickFolder: async () => null, updates: bridge({ get: async () => ({ ...SELF, available: { ...NEW, skipped: true } }) }) };
    await show(<Probe key="skipped" />);
    expect(mark()).toBe("none");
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

  it("says when a chosen version is ready, and restarts into it", async () => {
    const b = bridge();
    window.kotobaDesktop = { pickFolder: async () => null, updates: b };
    await show(<UpdateToast onView={vi.fn()} />);
    await act(async () => installing!({ ...IDLE, phase: "downloading", version: "0.3.0" }));
    expect(container.querySelector(".toast")).toBeNull();
    await act(async () => installing!({ ...IDLE, phase: "ready", version: "0.3.0" }));
    expect(container.textContent).toContain("Kotoba 0.3.0 is ready to install");
    await act(async () => buttonNamed("Restart to update")!.click());
    expect(b.restart).toHaveBeenCalledOnce();
  });
});
