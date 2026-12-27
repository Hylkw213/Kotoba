import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Settings } from "../api/types";
import { useReaderStore } from "../store/reader";
import { WelcomeDialog } from "./WelcomeDialog";

const api = vi.hoisted(() => ({
  getSettings: vi.fn(),
  listDocuments: vi.fn(),
  updateSettings: vi.fn(),
  syncLibrary: vi.fn(),
  preloadEngine: vi.fn(),
}));
vi.mock("../api/client", async (orig) => ({ ...(await orig<typeof import("../api/client")>()), ...api }));

const settings = (folder: string | null) => ({ library_folder_path: folder }) as Settings;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  for (const f of Object.values(api)) f.mockReset();
  api.getSettings.mockResolvedValue(settings(null));
  api.listDocuments.mockResolvedValue([]);
  api.preloadEngine.mockResolvedValue(undefined);
  localStorage.clear();
  useReaderStore.setState({ settings: settings(null), documents: [] });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(() => {
  act(() => root.unmount());
  container.remove();
  delete window.kotobaDesktop;
});

async function load() {
  act(() => root.unmount());
  root = createRoot(container);
  await act(async () => root.render(<WelcomeDialog />));
}
const dialog = () => container.querySelector('[role="dialog"]');
const button = (label: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === label);

describe("WelcomeDialog", () => {
  it("insists on a books folder, then closes and imports the books", async () => {
    const pickFolder = vi.fn<() => Promise<string | null>>().mockResolvedValueOnce(null).mockResolvedValue("/home/me/Books");
    window.kotobaDesktop = { pickFolder };
    api.updateSettings.mockResolvedValue(settings("/home/me/Books"));
    await load();
    expect(document.activeElement).toBe(dialog());
    act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })));
    expect(dialog()).toBeTruthy();
    await act(async () => button("Choose folder")!.click()); // cancelled in the picker
    expect(button("Choose folder")!.disabled).toBe(false);
    expect(api.updateSettings).not.toHaveBeenCalled();
    await act(async () => button("Choose folder")!.click());
    expect(api.updateSettings).toHaveBeenCalledWith({ library_folder_path: "/home/me/Books" });
    expect(api.syncLibrary).toHaveBeenCalled();
    expect(dialog()).toBeNull();
    act(() => useReaderStore.setState({ settings: settings(null) })); // cleared in Settings
    expect(dialog()).toBeNull();
  });

  it("saves the folder picked during setup without asking again, and fetches the voice model meanwhile", async () => {
    window.kotobaDesktop = { pickFolder: async () => null };
    localStorage.setItem("kotoba.firstFolder", "/home/me/Books");
    api.updateSettings.mockResolvedValue(settings("/home/me/Books"));
    let finding: boolean | null = null;
    api.syncLibrary.mockImplementation(async () => void (finding = useReaderStore.getState().findingBooks));
    await load();
    expect(dialog()).toBeNull();
    expect(api.updateSettings).toHaveBeenCalledWith({ library_folder_path: "/home/me/Books" });
    expect(finding).toBe(true);
    expect(useReaderStore.getState().findingBooks).toBe(false);
    expect(api.preloadEngine).toHaveBeenCalledWith("kokoro");
    expect(localStorage.getItem("kotoba.firstFolder")).toBeNull();
  });

  it("asks after all when that folder is refused, and says why", async () => {
    window.kotobaDesktop = { pickFolder: async () => null };
    localStorage.setItem("kotoba.firstFolder", "/mnt/gone");
    api.updateSettings.mockRejectedValue(new Error("/mnt/gone is not a folder"));
    await load();
    expect(dialog()).toBeTruthy();
    expect(container.querySelector('[role="alert"]')!.textContent).toBe("/mnt/gone is not a folder");
    expect(localStorage.getItem("kotoba.firstFolder")).toBeNull();
    expect(useReaderStore.getState().findingBooks).toBe(false);
  });

  it("leaves a library alone that got books or a folder in another way", async () => {
    window.kotobaDesktop = { pickFolder: async () => null };
    localStorage.setItem("kotoba.firstFolder", "/home/me/Other");
    api.getSettings.mockResolvedValueOnce(settings("/home/me/Books"));
    await load();
    expect(api.updateSettings).not.toHaveBeenCalled();
    expect(api.preloadEngine).not.toHaveBeenCalled();
    expect(localStorage.getItem("kotoba.firstFolder")).toBeNull();
  });

  it("says why a folder was refused and lets you pick another", async () => {
    window.kotobaDesktop = { pickFolder: async () => "/mnt/x" };
    api.updateSettings.mockRejectedValue(new Error("must be inside your home directory"));
    await load();
    await act(async () => button("Choose folder")!.click());
    expect(container.querySelector('[role="alert"]')!.textContent).toContain("inside your home");
    expect(button("Choose folder")!.disabled).toBe(false);
  });

  it("stays away from a library with books or a folder, and from a browser", async () => {
    await load();
    expect(dialog()).toBeNull();
    window.kotobaDesktop = { pickFolder: async () => null };
    api.listDocuments.mockResolvedValueOnce([{ id: "a" }]);
    await load();
    expect(dialog()).toBeNull();
    api.getSettings.mockResolvedValueOnce(settings("/home/me/Books"));
    await load();
    expect(dialog()).toBeNull();
  });

  it("waits for the next load when the api isn't up yet", async () => {
    window.kotobaDesktop = { pickFolder: async () => null };
    api.getSettings.mockRejectedValueOnce(new Error("503"));
    await load();
    expect(dialog()).toBeNull();
    await load();
    expect(dialog()).toBeTruthy();
  });
});
