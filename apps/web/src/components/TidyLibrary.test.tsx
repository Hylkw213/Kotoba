import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LibraryTidy } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  tidy: vi.fn(),
  undo: vi.fn(),
  getFolders: vi.fn(),
  applyFolders: vi.fn(),
  undoFolders: vi.fn(),
  saveSettings: vi.fn(async () => {}),
  loadSettings: vi.fn(async () => {}),
  handlers: {} as Record<string, () => void>,
  settings: { library_folder_path: "/home/u/Books", organize_library: true, collection_folders: false },
}));
vi.mock("../api/client", () => ({
  getLibraryTidy: mocks.get,
  tidyLibrary: mocks.tidy,
  undoLibraryTidy: mocks.undo,
  getCollectionFolders: mocks.getFolders,
  applyCollectionFolders: mocks.applyFolders,
  undoCollectionFolders: mocks.undoFolders,
}));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: (_url: string, handlers: Record<string, () => void>) => {
    mocks.handlers = handlers;
    return { close: () => {} };
  },
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (pick: (s: unknown) => unknown) =>
    pick({ settings: mocks.settings, saveSettings: mocks.saveSettings, loadSettings: mocks.loadSettings }),
}));

import { CollectionFoldersSetting, TidyNotice, TidySetting } from "./TidyLibrary";

const waiting: LibraryTidy = {
  enabled: true,
  confirmed: false,
  moves: [
    { title: "Postwar", from_path: "Postwar -- 97b2.epub", to_path: "Postwar.epub" },
    { title: "Dune", from_path: "d.epub", to_path: "Dune.epub" },
  ],
  pending: 0,
  pdf: 3,
  calibre: 1,
  uploads: 0,
  undoable: 0,
};
const done: LibraryTidy = { ...waiting, confirmed: true, moves: [], undoable: 2 };

let container: HTMLDivElement;
let root: Root;
const $ = <T extends HTMLElement>(selector: string) => document.querySelector<T>(selector);
const click = (selector: string) => act(async () => $(selector)!.click());

beforeEach(() => {
  vi.clearAllMocks();
  mocks.settings.organize_library = true;
  mocks.settings.collection_folders = false;
  container = document.body.appendChild(document.createElement("div"));
  root = createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
});

describe("TidyNotice", () => {
  it("shows the changes first and renames only on the button", async () => {
    mocks.get.mockResolvedValue(waiting);
    await act(async () => root.render(<TidyNotice />));
    expect($(".tidy-notice")!.textContent).toContain("2 books");
    await click(".tidy-review");
    expect($(".tidy-list")!.textContent).toContain("Postwar.epub");
    expect($(".tidy-list")!.textContent).toContain("Postwar -- 97b2.epub");
    expect($(".tidy-dialog")!.textContent).toContain("3 PDFs");
    expect($(".tidy-dialog")!.textContent).toContain("1 book managed by Calibre");
    expect(mocks.tidy).not.toHaveBeenCalled();

    mocks.tidy.mockResolvedValue({ moved: 2, failed: 0 });
    mocks.get.mockResolvedValue(done);
    await click(".tidy-agree");
    expect(mocks.tidy).toHaveBeenCalledTimes(1);
    expect($(".tidy-dialog")).toBeNull();
    expect($(".tidy-notice")).toBeNull();
  });

  it("Keep my file names turns it off", async () => {
    mocks.get.mockResolvedValue(waiting);
    await act(async () => root.render(<TidyNotice />));
    await click(".tidy-review");
    await click(".tidy-keep");
    expect(mocks.saveSettings).toHaveBeenCalledWith({ organize_library: false });
    expect(mocks.tidy).not.toHaveBeenCalled();
    expect($(".tidy-dialog")).toBeNull();
  });

  it("says when books couldn't be renamed", async () => {
    mocks.get.mockResolvedValue(waiting);
    mocks.tidy.mockResolvedValue({ moved: 1, failed: 1 });
    await act(async () => root.render(<TidyNotice />));
    await click(".tidy-review");
    await click(".tidy-agree");
    expect($(".tidy-dialog")!.textContent).toContain("1 book couldn't be renamed");
  });

  it("doesn't even look while tidying is off", async () => {
    mocks.settings.organize_library = false;
    await act(async () => root.render(<TidyNotice />));
    expect(mocks.get).not.toHaveBeenCalled();
    expect($(".tidy-notice")).toBeNull();
  });

  it("stays away when there is nothing to ask, and looks again on the event", async () => {
    mocks.get.mockResolvedValue(done);
    await act(async () => root.render(<TidyNotice />));
    expect($(".tidy-notice")).toBeNull();
    mocks.get.mockResolvedValue(waiting);
    await act(async () => mocks.handlers["library.tidy"]());
    expect($(".tidy-notice")).not.toBeNull();
  });
});

describe("TidySetting", () => {
  it("puts the old names back", async () => {
    mocks.get.mockResolvedValue(done);
    mocks.undo.mockResolvedValue({ moved: 1, failed: 1 });
    await act(async () => root.render(<TidySetting />));
    expect($(".settings-tidy-review")).toBeNull();
    await click(".settings-tidy-undo");
    expect(mocks.undo).toHaveBeenCalledTimes(1);
    expect(mocks.loadSettings).toHaveBeenCalled();
    expect(container.textContent).toContain("except for 1 file");
  });

  it("turning it on shows the changes, and renames nothing by itself", async () => {
    mocks.settings.organize_library = false;
    mocks.get.mockResolvedValue({ ...waiting, enabled: false });
    mocks.saveSettings.mockImplementationOnce(async () => {
      mocks.settings.organize_library = true;
    });
    await act(async () => root.render(<TidySetting />));
    expect($(".settings-tidy-review")).toBeNull();
    mocks.get.mockResolvedValue(waiting);
    await click("#settings-organize-library");
    expect(mocks.saveSettings).toHaveBeenCalledWith({ organize_library: true });
    expect($(".tidy-list")!.textContent).toContain("Postwar.epub");
    expect(mocks.tidy).not.toHaveBeenCalled();
  });

  it("turns it off, and offers the changes that wait for a yes", async () => {
    mocks.get.mockResolvedValue(waiting);
    await act(async () => root.render(<TidySetting />));
    expect($(".settings-tidy-review")).not.toBeNull();
    expect($(".settings-tidy-undo")).toBeNull();
    await click("#settings-organize-library");
    expect(mocks.saveSettings).toHaveBeenCalledWith({ organize_library: false });
  });
});

it("Settings keeps saying what couldn't be renamed (#359)", async () => {
  mocks.get.mockResolvedValue(waiting);
  await act(async () => root.render(<TidySetting />));
  await click(".settings-tidy-review");
  mocks.tidy.mockResolvedValue({ moved: 0, failed: 2 });
  mocks.get.mockResolvedValue({ ...waiting, confirmed: true });
  await click(".tidy-agree");
  expect($(".tidy-dialog")!.textContent).toContain("2 books couldn't be renamed");
});

describe("CollectionFoldersSetting", () => {
  const folders: LibraryTidy = {
    ...waiting,
    moves: [{ title: "Postwar", from_path: "Postwar.epub", to_path: "History/Postwar.epub" }],
    pdf: 0,
    calibre: 0,
    uploads: 2,
  };

  it("is off, shows what would move when turned on, and moves only on the button", async () => {
    mocks.getFolders.mockResolvedValue({ ...folders, enabled: false });
    mocks.saveSettings.mockImplementationOnce(async () => {
      mocks.settings.collection_folders = true;
    });
    await act(async () => root.render(<CollectionFoldersSetting />));
    expect($("#settings-collection-folders")!.getAttribute("aria-checked") ?? String(($("#settings-collection-folders") as HTMLInputElement).checked)).toBe("false");
    mocks.getFolders.mockResolvedValue(folders);
    await click("#settings-collection-folders");
    expect(mocks.saveSettings).toHaveBeenCalledWith({ collection_folders: true });
    expect($(".tidy-list")!.textContent).toContain("History/Postwar.epub");
    expect($(".tidy-dialog")!.textContent).toContain("2 uploads");
    expect(mocks.applyFolders).not.toHaveBeenCalled();
    mocks.applyFolders.mockResolvedValue({ moved: 1, failed: 0 });
    mocks.getFolders.mockResolvedValue({ ...folders, confirmed: true, moves: [], undoable: 1 });
    await click(".tidy-agree");
    expect(mocks.applyFolders).toHaveBeenCalledTimes(1);
    expect(mocks.tidy).not.toHaveBeenCalled();
    expect($(".tidy-dialog")).toBeNull();

    mocks.undoFolders.mockResolvedValue({ moved: 1, failed: 0 });
    await click(".settings-tidy-undo");
    expect(container.textContent).toContain("The books are back where they were.");
  });

  it("the library page reminds only when it is on", async () => {
    mocks.settings.organize_library = false;
    await act(async () => root.render(<TidyNotice />));
    expect(mocks.getFolders).not.toHaveBeenCalled();
    await act(async () => root.unmount());
    root = createRoot(container);
    mocks.settings.collection_folders = true;
    mocks.getFolders.mockResolvedValue(folders);
    await act(async () => root.render(<TidyNotice />));
    expect($(".tidy-notice")!.textContent).toContain("Kotoba can put 1 book in a folder");
  });
});
