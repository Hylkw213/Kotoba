import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Collection, Document, Settings } from "../api/types";
import { useCollectionsStore } from "../store/collections";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import { startLastLibrary } from "./lastLibrary";

vi.mock("../api/client", async (original) => ({ ...(await original<typeof import("../api/client")>()), getSettings: vi.fn() }));

const books = [{ id: "doc-a", title: "A" }] as Document[];
const settings = { library_folder_path: "/books" } as Settings;
const collections = [{ id: "c1", name: "Sea" }] as Collection[];
const empty = () => {
  useReaderStore.setState({ documents: [], settings: null, libraryLoaded: false, error: null });
  useCollectionsStore.setState({ collections: [] });
};
let stop = () => {};

beforeEach(() => {
  vi.useFakeTimers();
  vi.mocked(api.getSettings).mockReturnValue(new Promise(() => {}));
  window.localStorage.clear();
  empty();
});
afterEach(() => {
  stop();
  vi.useRealTimers();
  empty();
});

function remember(): void {
  stop = startLastLibrary();
  useCollectionsStore.setState({ collections });
  useReaderStore.setState({ settings });
  useReaderStore.setState({ documents: books, libraryLoaded: true });
  vi.advanceTimersByTime(2000);
  stop();
  empty();
}

describe("the last library", () => {
  it("is shown at the next start, before the api has answered", () => {
    remember();
    stop = startLastLibrary();
    expect(useReaderStore.getState()).toMatchObject({ documents: books, settings, libraryLoaded: false });
    expect(useCollectionsStore.getState().collections).toEqual(collections);
    expect(api.getSettings).toHaveBeenCalled();
  });

  it("is not shown by another build", () => {
    remember();
    const last = JSON.parse(window.localStorage.getItem("library.last")!);
    window.localStorage.setItem("library.last", JSON.stringify({ ...last, build: "older" }));
    stop = startLastLibrary();
    expect(useReaderStore.getState().documents).toEqual([]);
  });

  it("isn't overwritten when the library couldn't be loaded", () => {
    remember();
    stop = startLastLibrary();
    useReaderStore.setState({ documents: [], libraryLoaded: true, error: "no api" });
    vi.advanceTimersByTime(2000);
    expect(JSON.parse(window.localStorage.getItem("library.last")!).documents).toEqual(books);
  });

  it("survives nonsense in the storage", () => {
    window.localStorage.setItem("library.last", "{");
    stop = startLastLibrary();
    expect(useReaderStore.getState().documents).toEqual([]);
  });
});
