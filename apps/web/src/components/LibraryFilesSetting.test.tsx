// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  saveSettings: vi.fn(async () => {}),
  settings: { library_folder_path: "/books" as string | null, library_files: true },
  handlers: {} as Record<string, () => void>,
}));
vi.mock("../api/client", () => ({ getLibraryFiles: mocks.get }));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: (_url: string, handlers: Record<string, () => void>) => {
    mocks.handlers = handlers;
    return { close: () => {} };
  },
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (pick: (s: unknown) => unknown) => pick({ settings: mocks.settings, saveSettings: mocks.saveSettings }),
}));

import { LibraryFilesSetting } from "./LibraryFilesSetting";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let container: HTMLDivElement;
let root: Root;
const toggle = () => container.querySelector<HTMLInputElement>("#settings-library-files")!;

beforeEach(() => {
  container = document.body.appendChild(document.createElement("div"));
  root = createRoot(container);
  mocks.settings = { library_folder_path: "/books", library_files: true };
  mocks.get.mockReset().mockResolvedValue({ problems: [] });
  mocks.saveSettings.mockClear();
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("LibraryFilesSetting", () => {
  it("says what is wrong with a file, and stops when it is right again", async () => {
    await act(async () => root.render(<LibraryFilesSetting />));
    expect(container.textContent).not.toContain("collections.json");
    mocks.get.mockResolvedValue({ problems: [{ file: ".kotoba/collections.json", problem: "Two are called A." }] });
    await act(async () => mocks.handlers["library.files"]());
    expect(container.textContent).toContain(".kotoba/collections.json: Two are called A.");
    mocks.get.mockResolvedValue({ problems: [] });
    await act(async () => mocks.handlers["library.files"]());
    expect(container.textContent).not.toContain("Two are called A.");
  });

  it("turns on, and asks for nothing while it is off", async () => {
    mocks.settings.library_files = false;
    await act(async () => root.render(<LibraryFilesSetting />));
    expect(mocks.get).not.toHaveBeenCalled();
    await act(async () => toggle().click());
    expect(mocks.saveSettings).toHaveBeenCalledWith({ library_files: true });
  });

  it("needs a library folder", async () => {
    mocks.settings.library_folder_path = null;
    await act(async () => root.render(<LibraryFilesSetting />));
    expect(toggle().disabled).toBe(true);
    expect(container.textContent).toContain("Choose a library folder first");
  });
});
