import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StorageDoc, StorageLocation, StorageMove } from "../api/types";
import { MoveAudioDialog, StorageLocations, useStorageLocations } from "./StorageLocations";

const api = vi.hoisted(() => ({
  getStorageLocations: vi.fn(),
  getStorageDrives: vi.fn(async () => [] as unknown[]),
  addStorageLocation: vi.fn(),
  setDefaultStorageLocation: vi.fn(),
  removeStorageLocation: vi.fn(),
  moveAudio: vi.fn(),
  cancelAudioMove: vi.fn(async () => {}),
}));
vi.mock("../api/client", () => api);
vi.mock("../api/sse", () => ({ globalEventsUrl: () => "/events", subscribeToEvents: (...args: unknown[]) => events(...args) }));

const events = vi.hoisted(() => vi.fn((..._args: unknown[]) => ({ close() {} })));
const GB = 1e9;
const place = (id: string, over: Partial<StorageLocation> = {}): StorageLocation => ({
  id, name: id === "internal" ? "Kotoba's own folder" : id, path: `/x/${id}`, is_default: id === "internal", available: true,
  same_drive_as: null, free_bytes: 100 * GB, total_bytes: 500 * GB, books: 0, ...over,
});
const doc = (id: string, at: string, bytes = GB): StorageDoc => ({
  doc_id: id, title: `Book ${id}`, total_bytes: bytes, audio_bytes: bytes, exports_bytes: 0, voices: [], exports: [], location_id: at,
});
const list = (locations: StorageLocation[], moves: StorageMove[] = []) => ({ locations, moves });

function Page({ docs }: { docs: StorageDoc[] }) {
  const [selected, setSelected] = useState<string | null>(null);
  return <StorageLocations storage={useStorageLocations()} docs={docs} selected={selected} onSelect={setSelected} />;
}

describe("StorageLocations", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    vi.clearAllMocks();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    delete window.kotobaDesktop;
  });
  const show = async (node: React.ReactNode) => act(async () => root.render(node));
  const button = (text: string) => [...document.querySelectorAll("button")].find((b) => b.textContent?.includes(text) || b.getAttribute("aria-label") === text)!;
  const click = async (text: string) => act(async () => button(text).click());

  it("adds the picked drive, makes it the default and moves what there is", async () => {
    const both = list([place("internal"), place("hdd")]);
    api.getStorageLocations.mockResolvedValue(list([place("internal")]));
    api.addStorageLocation.mockResolvedValue(both);
    api.setDefaultStorageLocation.mockResolvedValue(both);
    api.moveAudio.mockResolvedValue(both);
    api.getStorageDrives.mockResolvedValue([
      { path: "/run/media/me/stick", name: "stick", free_bytes: GB, total_bytes: 8 * GB },
      { path: "/run/media/me/seagate", name: "seagate", free_bytes: 1500 * GB, total_bytes: 2000 * GB },
    ]);
    await show(<Page docs={[doc("a", "internal"), doc("b", "internal")]} />);
    await click("Add drive");
    expect(button("Drive, seagate – 1.5 TB free of 2.0 TB")).toBeTruthy(); // the roomiest
    await act(async () => document.querySelector("form")!.requestSubmit());
    expect(api.addStorageLocation).toHaveBeenCalledWith("/run/media/me/seagate");
    expect(document.body.textContent).toContain("2 books, 2.0 GB");
    await click("Done");
    expect(api.setDefaultStorageLocation).toHaveBeenCalledWith("hdd");
    expect(api.moveAudio).toHaveBeenCalledWith(["a", "b"], "hdd");
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("opens the system's picker for another location, and stays when that is closed", async () => {
    api.getStorageLocations.mockResolvedValue(list([place("internal")]));
    api.getStorageDrives.mockResolvedValue([]);
    api.addStorageLocation.mockResolvedValue(list([place("internal"), place("hdd")]));
    const pick = vi.fn<() => Promise<string | null>>().mockResolvedValueOnce(null).mockResolvedValue("/mnt/hdd");
    window.kotobaDesktop = { pickFolder: async () => null, pickStorageFolder: pick };
    await show(<Page docs={[]} />);
    await click("Add drive");
    expect(document.querySelector("#storage-path")).toBeNull();
    const submit = () => act(async () => document.querySelector("form")!.requestSubmit());
    await submit();
    expect(api.addStorageLocation).not.toHaveBeenCalled();
    await submit();
    expect(api.addStorageLocation).toHaveBeenCalledWith("/mnt/hdd");
    expect(document.body.textContent).toContain("hdd was added");
  });

  it("says why a folder can't be used, and asks for a path in a browser", async () => {
    api.getStorageLocations.mockResolvedValue(list([place("internal")]));
    api.addStorageLocation.mockRejectedValue(new Error("Not a folder"));
    await show(<Page docs={[]} />);
    await click("Add drive");
    const input = document.querySelector<HTMLInputElement>("#storage-path")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "/nope");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => document.querySelector("form")!.requestSubmit());
    expect(api.addStorageLocation).toHaveBeenCalledWith("/nope");
    expect(document.querySelector('[role="dialog"]')!.textContent).toContain("Not a folder");
  });

  it("keeps a drive with books, and only forgets one that is gone", async () => {
    api.getStorageLocations.mockResolvedValue(list([place("internal"), place("hdd", { books: 2 })]));
    await show(<Page docs={[doc("a", "hdd")]} />);
    await click("Options for hdd");
    expect(button("Remove…").disabled).toBe(true);
    act(() => root.unmount());
    root = createRoot(container);

    const gone = place("hdd", { books: 2, available: false, free_bytes: null, total_bytes: null, is_default: true });
    api.getStorageLocations.mockResolvedValue(list([place("internal", { is_default: false }), gone]));
    api.removeStorageLocation.mockResolvedValue(list([place("internal")]));
    await show(<Page docs={[]} />);
    expect(container.textContent).toContain("Not connected");
    expect(container.textContent).toContain("audio for new books goes to Kotoba’s own folder");
    await click("Options for hdd");
    await click("Remove…");
    expect(api.removeStorageLocation).not.toHaveBeenCalled();
    await act(async () => document.querySelector<HTMLButtonElement>('[data-confirm="yes"]')!.click());
    expect(api.removeStorageLocation).toHaveBeenCalledWith("hdd", true);
  });

  it("shows what is moved and what failed", async () => {
    const move = (id: string, state: StorageMove["state"], over = {}): StorageMove => ({
      doc_id: id, title: `Book ${id}`, to: "hdd", state, done_bytes: 0, total_bytes: 0, error: null, ...over,
    });
    api.getStorageLocations.mockResolvedValue(
      list([place("internal"), place("hdd")], [
        move("a", "moving", { done_bytes: GB, total_bytes: 4 * GB }), move("b", "waiting"), move("c", "failed", { error: "The drive is full." }),
      ]),
    );
    await show(<Page docs={[]} />);
    expect(container.textContent).toContain("Moving Book a to hdd · 1.0 GB of 4.0 GB · 1 more");
    expect(container.textContent).toContain("Book c wasn’t moved: The drive is full.");
    await click("Cancel operation");
    expect(api.cancelAudioMove.mock.calls).toEqual([["b"], ["a"]]); // all of it
  });

  it("says once why many books weren't moved", async () => {
    const move = (id: string, error: string): StorageMove => ({ doc_id: id, title: `Book ${id}`, to: "hdd", state: "failed", done_bytes: 0, total_bytes: 0, error });
    const all = list([place("internal"), place("hdd")], [move("a", "Needs 1.0 GB, 2 MB is free."), move("b", "Needs 2.5 GB, 2 MB is free."), move("c", "Broken.")]);
    api.getStorageLocations.mockResolvedValue(all);
    api.moveAudio.mockResolvedValue(all);
    await show(<Page docs={[]} />);
    expect(container.querySelectorAll('[role="alert"]')).toHaveLength(2);
    expect(container.textContent).toContain("2 books weren’t moved to hdd. The first, Book a: Needs 1.0 GB");
    await click("Try again");
    expect(api.moveAudio.mock.calls[0].slice(0, 2)).toEqual([["a", "b"], "hdd"]);
    api.cancelAudioMove.mockClear();
    await click("Dismiss");
    expect(api.cancelAudioMove.mock.calls).toEqual([["a"], ["b"]]);
  });

  it("empties a drive, with what the page doesn't list", async () => {
    const both = list([place("internal"), place("hdd", { books: 2 })]);
    api.getStorageLocations.mockResolvedValue(both);
    api.moveAudio.mockResolvedValue(both);
    await show(<Page docs={[doc("a", "hdd")]} />);
    await click("Options for hdd");
    await click("Move its books…");
    await act(async () => [...document.querySelectorAll("button")].find((b) => b.textContent === "Move")!.click());
    expect(api.moveAudio).toHaveBeenCalledWith(["a"], "internal", "hdd");
  });

  it("offers only drives the books fit on", async () => {
    const onMove = vi.fn(async () => {});
    const onClose = vi.fn();
    const places = [place("internal"), place("small", { free_bytes: 1.1 * GB }), place("gone", { available: false }), place("hdd")];
    await show(<MoveAudioDialog docs={[doc("a", "internal")]} locations={places} onMove={onMove} onClose={onClose} />);
    expect([...container.querySelectorAll<HTMLInputElement>("input")].map((i) => i.disabled)).toEqual([true, true, true, false]);
    await act(async () => [...container.querySelectorAll("button")].find((b) => b.textContent === "Move")!.click());
    expect(onMove).toHaveBeenCalledWith("hdd");
    expect(onClose).toHaveBeenCalled();
  });

  it("looks again when the connection is back", async () => {
    api.getStorageLocations.mockResolvedValue(list([place("internal"), place("hdd")]));
    await show(<Page docs={[]} />);
    api.getStorageLocations.mockResolvedValue(list([place("internal"), place("hdd", { available: false })]));
    const [, , onError, onReconnect] = events.mock.calls[0] as [string, object, undefined, () => void];
    expect(onError).toBeUndefined();
    await act(async () => onReconnect());
    expect(container.textContent).toContain("Not connected");
  });

  it("tells two places with the same name apart", async () => {
    const places = [place("internal"), place("one", { name: "hdd" }), place("two", { name: "hdd" })];
    await show(<MoveAudioDialog docs={[doc("a", "internal")]} locations={places} onMove={async () => {}} onClose={() => {}} />);
    expect(container.textContent).toContain("/x/one");
    expect(container.textContent).toContain("/x/two");
    expect(container.textContent).not.toContain("/x/internal");
  });
});
