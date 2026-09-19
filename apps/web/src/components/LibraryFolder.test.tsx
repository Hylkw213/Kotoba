import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document, LibraryBook, LibraryBooksResponse } from "../api/types";
import { LibraryFolder } from "./LibraryFolder";

// Same `vi.hoisted` + `importOriginal` pattern used elsewhere in this repo
// (see `SettingsDialog.test.tsx`) -- keeps the real `ApiError` class (the
// component does `err instanceof ApiError` for the 409-as-success check)
// and the real `encodeLibraryBookId`/`libraryCoverUrl` slash-safe URL
// building, while overriding just the network calls.
const mocks = vi.hoisted(() => ({
  getLibraryBooks:
    vi.fn<(params: { q?: string; limit?: number; offset?: number }) => Promise<LibraryBooksResponse>>(),
  importLibraryBook: vi.fn<(id: string) => Promise<Document>>(),
}));

vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    getLibraryBooks: (params: { q?: string; limit?: number; offset?: number }) =>
      mocks.getLibraryBooks(params),
    importLibraryBook: (id: string) => mocks.importLibraryBook(id),
  };
});

import { ApiError } from "../api/client";

const addDocument = vi.fn();
vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: { addDocument: typeof addDocument }) => unknown) =>
    selector({ addDocument }),
}));

function book(overrides: Partial<LibraryBook> = {}): LibraryBook {
  return {
    id: "b1.epub",
    title: "Foundation",
    format: "EPUB",
    has_cover: true,
    already_imported: false,
    ...overrides,
  };
}

function testDoc(): Document {
  return {
    id: "doc-imported",
    title: "Foundation",
    filename: "foundation.epub",
    format: "epub",
    page_count: 12,
    status: "uploaded",
    error: null,
    created_at: "2026-09-16T00:00:00Z",
    engine_id: null,
    voice_id: null,
    speed: 1,
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    position_sentence_id: null,
    position_offset_s: 0,
    total_words: null,
    has_cover: false,
  };
}

describe("LibraryFolder", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    vi.useFakeTimers();
    mocks.getLibraryBooks.mockReset();
    mocks.importLibraryBook.mockReset();
    addDocument.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    vi.useRealTimers();
  });

  async function renderTab(props: Partial<Parameters<typeof LibraryFolder>[0]> = {}) {
    await act(async () => {
      root.render(<LibraryFolder onOpenSettings={props.onOpenSettings} />);
      await Promise.resolve();
      await Promise.resolve();
    });
  }

  it("shows an empty message when the folder has no books", async () => {
    mocks.getLibraryBooks.mockResolvedValue({ books: [], total: 0 });
    await renderTab();

    expect(container.querySelector(".libraryfolder-empty-message")?.textContent).toBe(
      "No books found in this folder.",
    );
  });

  it("renders populated results: title, format badge, and an already-imported tile", async () => {
    mocks.getLibraryBooks.mockResolvedValue({
      books: [
        book({ id: "b1.epub", title: "Foundation", format: "EPUB" }),
        book({ id: "b2.pdf", title: "Dune", format: "PDF", already_imported: true }),
      ],
      total: 2,
    });
    await renderTab();

    const tiles = container.querySelectorAll(".libraryfolder-tile");
    expect(tiles).toHaveLength(2);

    const first = tiles[0];
    expect(first.querySelector(".library-item-title")?.textContent).toBe("Foundation");
    expect(first.querySelector(".library-item-format-badge")?.textContent).toBe("EPUB");
    expect(first.querySelector(".libraryfolder-import-button")?.textContent).toBe("Import");

    const second = tiles[1];
    expect(second.querySelector(".library-item-format-badge")?.textContent).toBe("PDF");
    expect(second.querySelector(".libraryfolder-imported-badge")?.textContent).toBe("Imported");
    expect(second.querySelector(".libraryfolder-import-button")).toBeNull();
  });

  it("debounces search input and refetches with q", async () => {
    mocks.getLibraryBooks.mockResolvedValue({ books: [book()], total: 1 });
    await renderTab();
    expect(mocks.getLibraryBooks).toHaveBeenCalledTimes(1);
    expect(mocks.getLibraryBooks).toHaveBeenLastCalledWith({ q: undefined, limit: 100, offset: 0 });

    const input = container.querySelector<HTMLInputElement>(".libraryfolder-search-input")!;
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
    await act(async () => {
      nativeSetter.call(input, "dune");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });

    // Not yet refetched -- still within the debounce window.
    expect(mocks.getLibraryBooks).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(300);
    });

    expect(mocks.getLibraryBooks).toHaveBeenCalledTimes(2);
    expect(mocks.getLibraryBooks).toHaveBeenLastCalledWith({ q: "dune", limit: 100, offset: 0 });
  });

  it("clicking Import calls importLibraryBook, shows a spinner state, then flips to Imported and updates the store", async () => {
    mocks.getLibraryBooks.mockResolvedValue({ books: [book({ id: "b1.epub" })], total: 1 });
    let resolveImport!: (doc: Document) => void;
    mocks.importLibraryBook.mockReturnValue(
      new Promise<Document>((resolve) => {
        resolveImport = resolve;
      }),
    );
    await renderTab();

    const button = container.querySelector<HTMLButtonElement>(".libraryfolder-import-button")!;
    await act(async () => {
      button.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });
    expect(mocks.importLibraryBook).toHaveBeenCalledWith("b1.epub");
    expect(container.querySelector(".libraryfolder-import-button")?.textContent).toBe("Importing…");
    expect(container.querySelector<HTMLButtonElement>(".libraryfolder-import-button")?.disabled).toBe(true);

    const doc = testDoc();
    await act(async () => {
      resolveImport(doc);
      await Promise.resolve();
    });

    expect(container.querySelector(".libraryfolder-imported-badge")?.textContent).toBe("Imported");
    expect(container.querySelector(".libraryfolder-import-button")).toBeNull();
    expect(addDocument).toHaveBeenCalledWith(doc);
  });

  it("treats a 409 (already imported) as success, flipping the tile to Imported", async () => {
    mocks.getLibraryBooks.mockResolvedValue({ books: [book({ id: "b1.epub" })], total: 1 });
    mocks.importLibraryBook.mockRejectedValue(new ApiError(409, "already imported"));
    await renderTab();

    const button = container.querySelector<HTMLButtonElement>(".libraryfolder-import-button")!;
    await act(async () => {
      button.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(container.querySelector(".libraryfolder-imported-badge")?.textContent).toBe("Imported");
    expect(container.querySelector(".libraryfolder-row-error")).toBeNull();
    expect(addDocument).not.toHaveBeenCalled();
  });

  it("shows a tile-level error (not Imported) for a non-409 import failure, with a Retry button", async () => {
    mocks.getLibraryBooks.mockResolvedValue({ books: [book({ id: "b1.epub" })], total: 1 });
    mocks.importLibraryBook.mockRejectedValue(new ApiError(400, "source file missing"));
    await renderTab();

    const button = container.querySelector<HTMLButtonElement>(".libraryfolder-import-button")!;
    await act(async () => {
      button.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(container.querySelector(".libraryfolder-row-error")?.textContent).toBe("source file missing");
    expect(container.querySelector(".libraryfolder-imported-badge")).toBeNull();
    expect(container.querySelector(".libraryfolder-import-button")?.textContent).toBe("Retry");
  });

  it("shows the server's detail and an Open Settings link when the initial list load 400s", async () => {
    mocks.getLibraryBooks.mockRejectedValue(
      new ApiError(400, "Library folder not configured -- set it in Settings"),
    );
    const onOpenSettings = vi.fn();
    await renderTab({ onOpenSettings });

    expect(container.querySelector(".libraryfolder-empty-message")?.textContent).toBe(
      "Library folder not configured -- set it in Settings",
    );
    const settingsButton = container.querySelector<HTMLButtonElement>(".libraryfolder-open-settings")!;
    expect(settingsButton).toBeTruthy();
    await act(async () => {
      settingsButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
  });

  it('shows "Load more" when total exceeds the current page, and paginates on click', async () => {
    mocks.getLibraryBooks.mockResolvedValueOnce({
      books: [book({ id: "b1.epub", title: "Book One" })],
      total: 2,
    });
    await renderTab();

    const loadMore = container.querySelector<HTMLButtonElement>(".libraryfolder-load-more");
    expect(loadMore).toBeTruthy();
    expect(container.querySelectorAll(".libraryfolder-tile")).toHaveLength(1);

    mocks.getLibraryBooks.mockResolvedValueOnce({
      books: [book({ id: "b2.epub", title: "Book Two" })],
      total: 2,
    });
    await act(async () => {
      loadMore!.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(mocks.getLibraryBooks).toHaveBeenLastCalledWith({ q: undefined, limit: 100, offset: 100 });
    const titles = Array.from(container.querySelectorAll(".library-item-title")).map((t) => t.textContent);
    expect(titles).toEqual(["Book One", "Book Two"]);
    // Both fit now -- no more pages left.
    expect(container.querySelector(".libraryfolder-load-more")).toBeNull();
  });

  it("falls back to the placeholder cover on an image load error", async () => {
    mocks.getLibraryBooks.mockResolvedValue({ books: [book({ id: "b1.epub", has_cover: true })], total: 1 });
    await renderTab();

    const img = container.querySelector<HTMLImageElement>("img.library-item-cover");
    expect(img).toBeTruthy();
    await act(async () => {
      img!.dispatchEvent(new Event("error", { bubbles: true }));
    });

    expect(container.querySelector(".library-item-cover-placeholder")).toBeTruthy();
    expect(container.querySelector("img.library-item-cover")).toBeNull();
  });

  it("renders a placeholder box (no <img>) when has_cover is false", async () => {
    mocks.getLibraryBooks.mockResolvedValue({ books: [book({ id: "b1.epub", has_cover: false })], total: 1 });
    await renderTab();

    expect(container.querySelector("img.library-item-cover")).toBeNull();
    expect(container.querySelector(".library-item-cover-placeholder")).toBeTruthy();
  });

  // The exact bug the slash-safe URL encoding in `api/client.ts` guards
  // against: a book nested in subfolders has an id containing "/" --
  // encoding the whole id as one segment would turn it into a literal
  // "%2F" that the backend's `:path` route does not decode back to a
  // slash, 404ing both the cover image and the import call.
  describe("book ids containing '/' (nested folders)", () => {
    const nestedId = "Sub/Folder/Book.epub";

    it("builds the cover <img src> with each path segment encoded, not the whole id as one segment", async () => {
      mocks.getLibraryBooks.mockResolvedValue({
        books: [book({ id: nestedId, has_cover: true })],
        total: 1,
      });
      await renderTab();

      const img = container.querySelector<HTMLImageElement>("img.library-item-cover");
      expect(img?.getAttribute("src")).toBe("/api/library/books/Sub/Folder/Book.epub/cover");
      // Never a %2F-mangled single segment.
      expect(img?.getAttribute("src")).not.toContain("%2F");
    });

    it("calls importLibraryBook with the raw (unencoded) id -- encoding happens inside the client, once", async () => {
      mocks.getLibraryBooks.mockResolvedValue({
        books: [book({ id: nestedId })],
        total: 1,
      });
      mocks.importLibraryBook.mockResolvedValue(testDoc());
      await renderTab();

      const button = container.querySelector<HTMLButtonElement>(".libraryfolder-import-button")!;
      await act(async () => {
        button.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
        await Promise.resolve();
      });

      expect(mocks.importLibraryBook).toHaveBeenCalledWith(nestedId);
    });
  });
});
