import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SetupDialog, splitDetail } from "./SetupDialog";
import { followSetup, useSetupStore } from "../store/setup";
import type { SetupBridge, SetupStatus } from "../lib/desktop";

function fakeBridge(initial: SetupStatus) {
  let listener: ((s: SetupStatus) => void) | null = null;
  const b: SetupBridge & { push: (s: SetupStatus) => void } = {
    get: vi.fn(async () => initial),
    onStatus: vi.fn((cb) => {
      listener = cb;
      return () => {
        listener = null;
      };
    }),
    action: vi.fn(),
    push: (s) => act(() => listener?.(s)),
  };
  return b;
}

let container: HTMLDivElement;
let root: Root;
let stop = () => {};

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
  stop();
  localStorage.clear();
  useSetupStore.setState(useSetupStore.getInitialState());
});

async function mount(b: SetupBridge) {
  window.kotobaDesktop = { pickFolder: async () => null, setup: b };
  await act(async () => {
    stop = followSetup();
    root.render(<SetupDialog />);
  });
}

const button = (label: string) => Array.from(container.querySelectorAll("button")).find((b) => b.textContent?.includes(label));

describe("SetupDialog", () => {
  it("renders nothing outside the desktop app", async () => {
    await act(async () => {
      root.render(<SetupDialog />);
    });
    expect(container.innerHTML).toBe("");
  });

  it("renders nothing when there is no setup going on", async () => {
    await mount(fakeBridge({ phase: "ready" }));
    expect(container.innerHTML).toBe("");
  });

  it("shows the step, the percentage and the download detail, and follows updates", async () => {
    const b = fakeBridge({ phase: "progress", blocking: true, text: "Downloading torch (6.2 GB)…", fraction: 0.4321, detail: "2.7 GB of 6.2 GB · 20 MB/s" });
    await mount(b);
    expect(container.querySelector("h2")?.textContent).toBe("Setting up Kotoba");
    expect(container.textContent).toContain("Downloading torch (6.2 GB)…");
    expect(container.textContent).toContain("43%");
    expect(container.textContent).toContain("2.7 GB of 6.2 GB · 20 MB/s");
    expect(container.querySelector('[role="progressbar"]')?.getAttribute("aria-valuenow")).toBe("43");
    expect(container.textContent).toContain("only happens once");

    b.push({ phase: "progress", blocking: true, text: "Installing Python packages…", fraction: 0.9, detail: "Prepared 97 packages", resumed: true });
    expect(container.textContent).toContain("90%");
    expect(container.textContent).toContain("Continuing where the last setup stopped.");
  });

  it("shows an indeterminate bar when there's no fraction", async () => {
    await mount(fakeBridge({ phase: "progress", blocking: true, text: "Checking required programs…", fraction: null }));
    const bar = container.querySelector('[role="progressbar"]');
    expect(bar?.classList.contains("ui-progress-bar--indeterminate")).toBe(true);
    expect(bar?.hasAttribute("aria-valuenow")).toBe(false);
  });

  it("asks for the books folder during the download, keeps the answer, and lets you change it", async () => {
    const b = fakeBridge({ phase: "progress", blocking: true, text: "Downloading…", fraction: 0.5 });
    await mount(b);
    const pickFolder = vi.fn<(at?: string) => Promise<string | null>>().mockResolvedValueOnce(null).mockResolvedValueOnce("/home/me/Books").mockResolvedValue("/home/me/More");
    window.kotobaDesktop!.pickFolder = pickFolder;
    expect(container.textContent).toContain("Where are your books?");
    await act(async () => button("Choose folder")!.click()); // cancelled
    expect(localStorage.getItem("kotoba.firstFolder")).toBeNull();
    await act(async () => button("Choose folder")!.click());
    expect(localStorage.getItem("kotoba.firstFolder")).toBe("/home/me/Books");
    expect(container.querySelector(".setup-folder")?.textContent).toContain("/home/me/Books");
    await act(async () => button("Change")!.click());
    expect(pickFolder).toHaveBeenLastCalledWith("/home/me/Books");
    expect(localStorage.getItem("kotoba.firstFolder")).toBe("/home/me/More");
    b.push({ phase: "progress", blocking: true, text: "Downloading…", fraction: 0.6 });
    expect(container.textContent).toContain("/home/me/More");
  });

  it("makes a folder for someone who has none", async () => {
    const b = fakeBridge({ phase: "progress", blocking: true, text: "Downloading…", fraction: 0.5 });
    await mount(b);
    expect(button("Make a new folder")).toBeUndefined(); // an older desktop app
    window.kotobaDesktop!.makeBooksFolder = vi.fn().mockRejectedValueOnce(new Error("no space")).mockResolvedValue("/home/me/Kotoba Books");
    b.push({ phase: "progress", blocking: true, text: "Downloading…", fraction: 0.6 });
    await act(async () => button("Make a new folder")!.click());
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("Choose one yourself");
    await act(async () => button("Make a new folder")!.click());
    expect(localStorage.getItem("kotoba.firstFolder")).toBe("/home/me/Kotoba Books");
    expect(container.querySelector(".setup-folder-name")?.textContent).toBe("Kotoba Books");
  });

  it("doesn't welcome someone who has a library already (an update needs new packages)", async () => {
    await mount(fakeBridge({ phase: "progress", blocking: true, text: "Downloading…", fraction: 0.5, returning: true }));
    expect(container.querySelector("h2")?.textContent).toBe("Getting Kotoba ready");
    expect(container.textContent).toContain("Your books and settings stay as they are.");
    expect(container.textContent).not.toContain("only happens once");
    expect(container.textContent).not.toContain("Where are your books?");
  });

  it("shows an error with its buttons, command and details, and sends the actions", async () => {
    const b = fakeBridge({
      phase: "error",
      text: "Setup couldn’t finish",
      detail: "What's already downloaded is kept, so Retry continues from where it stopped.\n\nInstalling Python packages failed (exit 2):\nnetwork down",
      command: "sudo pacman -S ffmpeg",
      buttons: [{ id: "retry", label: "Retry" }, { id: "quit", label: "Quit" }],
    });
    await mount(b);
    expect(container.querySelector("h2")?.textContent).toBe("Setup couldn’t finish");
    expect(container.querySelector(".setup-intro")?.textContent).toContain("Retry continues");
    expect(container.querySelector("pre")?.textContent).toContain("network down");
    act(() => button("Retry")!.click());
    act(() => button("Quit")!.click());
    act(() => button("Copy")!.click());
    expect(b.action).toHaveBeenNthCalledWith(1, "retry", undefined);
    expect(b.action).toHaveBeenNthCalledWith(2, "quit", undefined);
    expect(b.action).toHaveBeenNthCalledWith(3, "copy", "sudo pacman -S ffmpeg");
  });

  it("shows the advice and folds the details when they come separately (#253)", async () => {
    const b = fakeBridge({
      phase: "error",
      text: "No internet connection",
      detail: "ignored when advice/details are given",
      advice: "Kotoba couldn't reach the download server. Retry when you're back online.",
      details: "error: Failed to fetch\n  Caused by: Network is unreachable (os error 101)\n\nDownloading numpy (15.7MiB)",
    });
    await mount(b);
    expect(container.querySelector("h2")?.textContent).toBe("No internet connection");
    expect(container.querySelector(".setup-intro")?.textContent).toBe(
      "Kotoba couldn't reach the download server. Retry when you're back online.",
    );
    const details = container.querySelector("details.setup-error-details") as HTMLDetailsElement;
    expect(details.open).toBe(false);
    expect(details.querySelector("pre")?.textContent?.startsWith("error: Failed to fetch")).toBe(true);
    expect(container.textContent).not.toContain("ignored when");
  });

  it("stays away while books can be opened, or soon will be", async () => {
    const b = fakeBridge({ phase: "progress", stage: "opening", text: "Downloading…", fraction: 0.5 });
    await mount(b);
    expect(container.innerHTML).toBe("");
    b.push({ phase: "error", stage: "voice", text: "No internet connection" });
    expect(container.innerHTML).toBe("");
    b.push({ phase: "error", stage: "opening", text: "No internet connection" });
    expect(container.querySelector("h2")?.textContent).toBe("No internet connection");
  });

  it("shows 'ready' for the moment before the page reloads", async () => {
    const b = fakeBridge({ phase: "progress", blocking: true, text: "Starting Kotoba…", fraction: 1 });
    await mount(b);
    b.push({ phase: "ready", blocking: true, text: "Kotoba is ready", fraction: 1 });
    expect(container.querySelector("h2")?.textContent).toBe("Kotoba is ready");
    expect(container.textContent).toContain("100%");
  });
});

describe("splitDetail", () => {
  it("shows a short first paragraph and folds the rest", () => {
    expect(splitDetail("Kept.\n\nlog tail")).toEqual(["Kept.", "log tail"]);
    expect(splitDetail("Missing: ffmpeg.")).toEqual(["Missing: ffmpeg.", ""]);
  });
  it("folds everything when the start is already technical", () => {
    expect(splitDetail("line1\nline2\n\nmore")).toEqual(["", "line1\nline2\n\nmore"]);
    expect(splitDetail(undefined)).toEqual(["", ""]);
  });
});
