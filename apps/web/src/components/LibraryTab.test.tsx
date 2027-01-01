import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document, Settings } from "../api/types";
import { useCollectionsStore } from "../store/collections";
import { useReaderStore } from "../store/reader";
import { useUploadsStore } from "../store/uploads";
import { LibraryTab } from "./LibraryTab";

vi.mock("../api/sse", () => ({ globalEventsUrl: () => "/events", subscribeToEvents: () => ({ close() {} }) }));
vi.mock("../api/client", async (original) => ({
  ...(await original<object>()),
  getLibraryStatus: async () => ({ reachable: true }),
  listCollections: async () => collections,
  createCollection: async (name: string) => {
    const made = { id: "c2", name };
    collections = [...collections, made];
    return made;
  },
}));
vi.mock("./Library", () => ({ Library: ({ header }: { header?: (selection: undefined) => ReactNode }) => header?.(undefined) ?? null }));
vi.mock("./ReadNextRow", () => ({ ReadNextRow: () => null }));
vi.mock("./ContinueRow", () => ({ ContinueRow: ({ docs }: { docs: Document[] }) => <p className="continue">{docs.map((d) => d.id).join()}</p> }));
vi.mock("./TidyLibrary", () => ({ TidyNotice: () => null }));
vi.mock("./AddToLearningDialog", () => ({ AddToLearningDialog: ({ files }: { files?: File[] }) => <p>learn {files?.[0]?.name}</p> }));
vi.mock("../lib/useReferences", () => ({ useReferences: () => ({}) }));

let collections = [{ id: "c1", name: "Trip" }];
const book = new File(["x"], "a.epub");
let root: Root;
let box: HTMLDivElement;
beforeEach(() => {
  localStorage.clear();
  collections = [{ id: "c1", name: "Trip" }];
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  useReaderStore.setState({
    settings: { library_folder_path: "/b" } as Settings,
    documents: [{ id: "d", title: "D", learning: true, collection_ids: [], library_book_id: "d.epub" } as unknown as Document],
  });
  useCollectionsStore.setState({ collections: [{ id: "c1", name: "Trip" }] as never });
  useUploadsStore.setState({ done: 0, total: 0, running: false, run: { added: [], failed: [] } });
});
afterEach(() => {
  act(() => root.unmount());
  box.remove();
});
const show = async (props: Partial<Parameters<typeof LibraryTab>[0]> = {}) => {
  const onAdd = vi.fn();
  await act(async () => root.render(<LibraryTab currentDocId={null} onSelect={() => {}} fullPage onAdd={onAdd} {...props} />));
  return onAdd;
};
/** Chooses `files` in the file dialog, which opens the one with collections. */
const choose = (files = [book]) =>
  act(async () => {
    const input = box.querySelector<HTMLInputElement>('input[type="file"]')!;
    Object.defineProperty(input, "files", { value: files, configurable: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });
const add = () => act(async () => document.querySelector<HTMLButtonElement>('.add-books-dialog button[type="submit"]')!.click());
const pick = (collection: string) =>
  act(async () => [...document.querySelectorAll<HTMLButtonElement>(".add-books-into button")].find((b) => b.textContent === collection)!.click());

describe("adding books in the library", () => {
  it("offers it among the tools of the page, as quiet as the others", async () => {
    const onAdd = await show();
    const button = box.querySelector<HTMLButtonElement>(".ui-page-header-tools button")!;
    expect(button.textContent).toBe("Add book…");
    expect(button.className).not.toContain("primary");
    act(() => button.click());
    const items = [...document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')];
    expect(items.map((i) => i.textContent)).toEqual([expect.stringContaining("Books to listen to"), expect.stringContaining("Audiobook"), expect.stringContaining("Language book")]);
    await act(async () => items[2].click());
    expect(box.textContent).toContain("learn");
    await choose();
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], null);
  });

  it("puts them in the collection that is shown", async () => {
    localStorage.setItem("library.shelf", "c:c1");
    const onAdd = await show();
    await choose();
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], "c1");
    expect(localStorage.getItem("library.shelf")).toBe("c:c1");
  });

  it("puts them in the one collection that is on, next to other shelves, but not in one of two", async () => {
    localStorage.setItem("library.shelf", "finished,c:c1");
    const onAdd = await show();
    await choose();
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], "c1");
    // "Finished" would hide the new book.
    expect(localStorage.getItem("library.shelf")).toBe("c:c1");
    collections = [...collections, { id: "c3", name: "Home" }];
    localStorage.setItem("library.shelf", "c:c1,c:c3");
    act(() => root.unmount());
    root = createRoot(box);
    const again = await show();
    await choose();
    await add();
    expect(again).toHaveBeenCalledWith([book], null);
  });

  it("shows all books again from a shelf a new book isn't on", async () => {
    localStorage.setItem("library.shelf", "finished");
    const onAdd = await show();
    await choose();
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], null);
    expect(localStorage.getItem("library.shelf")).not.toBe("finished");
  });

  it("takes dropped books the same way, on Languages with its dialog", async () => {
    const onAdd = await show({ dropped: [book] });
    expect(onAdd).toHaveBeenCalledWith([book], null);
    act(() => root.unmount());
    root = createRoot(box);
    const again = await show({ dropped: [book], learning: true });
    expect(again).not.toHaveBeenCalled();
    expect(box.querySelector(".ui-page-header-tools button")!.textContent).toBe("Add book…");
    expect(box.textContent).toContain("learn a.epub");
  });

  it("puts them in the collection chosen for them, and shows it", async () => {
    const onAdd = await show();
    await choose();
    expect(onAdd).not.toHaveBeenCalled();
    await pick("Trip");
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], "c1");
    expect(localStorage.getItem("library.shelf")).toBe("c:c1");
    expect(document.querySelector(".add-books-dialog")).toBeNull();
  });

  it("says at once which file can't be read, and leaves it out", async () => {
    const onAdd = await show();
    await choose([book, new File(["x"], "photo.png")]);
    expect(document.querySelector(".add-books-files")!.textContent).toContain("photoOnly PDF, EPUB");
    expect(document.querySelector('.add-books-dialog button[type="submit"]')!.textContent).toBe("Add book");
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], null);
  });

  it("opens a book without adding it, which is then only under Continue", async () => {
    const onSelect = vi.fn();
    const uploadAndTrack = vi.fn(async () => ({ id: "once" }) as unknown as Document);
    useReaderStore.setState({ uploadAndTrack });
    const onAdd = await show({ onSelect });
    await choose();
    const button = [...document.querySelectorAll<HTMLButtonElement>(".add-books-dialog button")].find((b) => b.textContent === "Open without adding")!;
    await act(async () => button.click());
    expect(uploadAndTrack).toHaveBeenCalledWith(book, true);
    expect(onSelect).toHaveBeenCalledWith("once");
    expect(onAdd).not.toHaveBeenCalled();
    expect(document.querySelector(".add-books-dialog")).toBeNull();
    await act(async () => useReaderStore.setState((s) => ({ documents: [{ ...s.documents[0], id: "once", ephemeral: true }, ...s.documents] })));
    expect(box.querySelectorAll(".collection-chip")[1].textContent).toBe("Not started1");
    expect(box.querySelector(".continue")!.textContent).toContain("once"); // the one place it is
    await act(async () => useReaderStore.setState((s) => ({ documents: s.documents.slice(0, 1) })));
    expect(box.textContent).toContain("No books yet");
  });

  it("finds a book that was only opened, and only that one goes under Continue then", async () => {
    await show();
    const doc = { title: "Moby Dick", collection_ids: [], status: "ready" };
    await act(async () => useReaderStore.setState((s) => ({ documents: [{ ...doc, id: "once", ephemeral: true } as unknown as Document, ...s.documents] })));
    const search = box.querySelector<HTMLInputElement>('input[type="search"], input[placeholder="Search"]')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(search, "moby");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(box.querySelector(".continue")!.textContent).toBe("once");
  });

  it("takes more books in the dialog, each once", async () => {
    const onAdd = await show();
    await choose();
    const second = new File(["y"], "b.epub");
    const input = document.querySelector<HTMLInputElement>('.add-books-more input[type="file"]')!;
    Object.defineProperty(input, "files", { value: [second, book], configurable: true });
    await act(async () => void input.dispatchEvent(new Event("change", { bubbles: true })));
    expect(document.querySelectorAll(".add-books-files li")).toHaveLength(2);
    expect(document.querySelector('.add-books-dialog button[type="submit"]')!.textContent).toBe("Add 2 books");
    await add();
    expect(onAdd).toHaveBeenCalledWith([book, second], null);
  });

  it("can leave the collection that is shown out", async () => {
    localStorage.setItem("library.shelf", "c:c1");
    const onAdd = await show();
    await choose();
    await pick("Trip");
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], null);
  });

  it("makes a new collection there and then", async () => {
    const onAdd = await show();
    await choose();
    await pick("New collection");
    const name = document.querySelector<HTMLInputElement>('[aria-label="New collection name"]')!;
    act(() => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(name, "Summer");
      name.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(collections).toHaveLength(1); // not before the books are added
    await add();
    expect(onAdd).toHaveBeenCalledWith([book], "c2");
  });

  it("says how it is going and what couldn't be read", async () => {
    await show();
    act(() => useUploadsStore.setState({ running: true, done: 1, total: 3 }));
    expect(box.textContent).toContain("Adding 2 of 3…");
    act(() => useUploadsStore.setState({ running: false, run: { added: [], failed: [{ name: "x.epub", reason: "not a valid EPUB" }] } }));
    expect(box.textContent).toContain("not a valid EPUB");
    act(() => useUploadsStore.setState({ run: { added: [{ id: "n" } as unknown as Document], failed: [] } }));
    expect(box.textContent).toContain("Added 1 book.");
  });
});

describe("sorting the library", () => {
  const trigger = () => box.querySelector<HTMLButtonElement>(".library-tab-sort button")!;
  const choices = () => [...box.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')];
  const SORTS = ["Recently added", "Title", "Author", "Series"];

  it.each([true, false])("is one choice, marked and remembered (full page: %s)", async (fullPage) => {
    await show({ fullPage });
    expect(trigger().getAttribute("aria-label")).toBe("Sort library, Sort: Recently added");
    act(() => trigger().click());
    expect(choices().map((c) => c.textContent)).toEqual(SORTS);
    expect(choices().map((c) => c.getAttribute("aria-checked"))).toEqual(["true", "false", "false", "false"]);
    act(() => choices()[2].click());
    act(() => root.unmount());
    root = createRoot(box);
    await show({ fullPage });
    expect(trigger().getAttribute("aria-label")).toBe("Sort library, Sort: Author");
  });

  it("has My order with one collection shown, and waits without it", async () => {
    localStorage.setItem("library.shelf", "c:c1");
    await show();
    act(() => trigger().click());
    expect(choices().map((c) => c.textContent)).toEqual([...SORTS, "My order"]);
    act(() => choices()[4].click());
    expect(trigger().getAttribute("aria-label")).toBe("Sort library, Sort: My order");
    act(() => box.querySelector<HTMLButtonElement>(".filter-clear")!.click());
    expect(trigger().getAttribute("aria-label")).toBe("Sort library, Sort: Recently added");
    expect(localStorage.getItem("library.sort")).toBe("custom");
  });
});
