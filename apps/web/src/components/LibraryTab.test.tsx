import { act } from "react";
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
  listCollections: async () => [{ id: "c1", name: "Trip" }],
}));
vi.mock("./Library", () => ({ Library: () => null }));
vi.mock("./ContinueRow", () => ({ ContinueRow: () => null }));
vi.mock("./TidyLibrary", () => ({ TidyNotice: () => null }));
vi.mock("./AddToLearningDialog", () => ({ AddToLearningDialog: ({ files }: { files?: File[] }) => <p>learn {files?.[0]?.name}</p> }));
vi.mock("../lib/useReferences", () => ({ useReferences: () => ({}) }));

const book = new File(["x"], "a.epub");
let root: Root;
let box: HTMLDivElement;
beforeEach(() => {
  localStorage.clear();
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
const choose = () =>
  act(async () => {
    const input = box.querySelector<HTMLInputElement>('input[type="file"]')!;
    Object.defineProperty(input, "files", { value: [book], configurable: true });
    input.dispatchEvent(new Event("change", { bubbles: true }));
  });

describe("adding books in the library", () => {
  it("offers it among the tools of the page, as quiet as the others", async () => {
    const onAdd = await show();
    const button = box.querySelector<HTMLButtonElement>(".ui-page-header-tools button")!;
    expect(button.textContent).toBe("Add book…");
    expect(button.className).not.toContain("primary");
    act(() => button.click());
    const items = [...document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')];
    expect(items.map((i) => i.textContent)).toEqual([expect.stringContaining("Books to listen to"), expect.stringContaining("Language learning book")]);
    await act(async () => items[1].click());
    expect(box.textContent).toContain("learn");
    await choose();
    expect(onAdd).toHaveBeenCalledWith([book], null);
  });

  it("puts them in the collection that is shown", async () => {
    localStorage.setItem("library.shelf", "c:c1");
    const onAdd = await show();
    await choose();
    expect(onAdd).toHaveBeenCalledWith([book], "c1");
    expect(localStorage.getItem("library.shelf")).toBe("c:c1");
  });

  it("shows all books again from a shelf a new book isn't on", async () => {
    localStorage.setItem("library.shelf", "finished");
    const onAdd = await show();
    await choose();
    expect(onAdd).toHaveBeenCalledWith([book], null);
    expect(localStorage.getItem("library.shelf")).not.toBe("finished");
  });

  it("takes dropped books the same way, on Learning with its dialog", async () => {
    const onAdd = await show({ dropped: [book] });
    expect(onAdd).toHaveBeenCalledWith([book], null);
    localStorage.setItem("library.shelf", "learning");
    act(() => root.unmount());
    root = createRoot(box);
    const again = await show({ dropped: [book] });
    expect(again).not.toHaveBeenCalled();
    expect(box.querySelector(".ui-page-header-tools button")!.textContent).toBe("Add language book…");
    expect(box.textContent).toContain("learn a.epub");
  });

  it("says how it is going and what couldn't be read", async () => {
    await show();
    act(() => useUploadsStore.setState({ running: true, done: 1, total: 3 }));
    expect(box.textContent).toContain("Adding 2 of 3…");
    act(() => useUploadsStore.setState({ running: false, run: { added: [], failed: [{ name: "x.epub", reason: "not a valid EPUB" }] } }));
    expect(box.textContent).toContain("not a valid EPUB");
  });
});

describe("sorting and grouping the library", () => {
  const trigger = () => box.querySelector<HTMLButtonElement>(".library-tab-sort button")!;
  const choices = () => [...box.querySelectorAll<HTMLButtonElement>('.library-tab-sort [role="menuitemradio"]')];

  it.each([true, false])("offers the same choices, marks the one in use and remembers it (full page: %s)", async (fullPage) => {
    await show({ fullPage });
    expect(trigger().getAttribute("aria-label")).toBe("Sort library, Sort: Recently added");
    act(() => trigger().click());
    expect(choices().map((c) => c.textContent)).toEqual(["Sort: Recently added", "Group: Title", "Group: Author", "Group: Series"]);
    expect(choices().map((c) => c.getAttribute("aria-checked"))).toEqual(["true", "false", "false", "false"]);
    act(() => choices()[2].click());
    expect(trigger().getAttribute("aria-label")).toBe("Sort library, Group: Author");
    act(() => root.unmount());
    root = createRoot(box);
    await show({ fullPage });
    expect(trigger().getAttribute("aria-label")).toBe("Sort library, Group: Author");
  });
});
