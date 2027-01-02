import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Engine, StorageAudio, StorageDoc } from "../api/types";
import { OnDiskTab, classify, mixLabel, voiceLabel } from "./OnDiskTab";

const state = vi.hoisted(() => ({
  documents: [] as unknown[],
  engines: [] as unknown[],
  generation: { items: [] as { doc_id: string }[] },
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof state) => unknown) => selector(state),
}));
const api = vi.hoisted(() => ({
  getStorageAudio: vi.fn(),
  deleteDocAudio: vi.fn(async () => {}),
  deleteUnusedAudio: vi.fn(async () => {}),
  deleteExport: vi.fn(async () => {}),
  getStorageLocations: vi.fn(async () => ({ locations: [], moves: [] }) as unknown),
  moveAudio: vi.fn(async () => ({ locations: [], moves: [] }) as unknown),
  docCoverUrl: (id: string) => `/c/${id}`,
}));
vi.mock("../api/client", () => api);
vi.mock("./PrepareDialog", () => ({
  PrepareDialog: ({ docs }: { docs: { id: string }[] }) => <div data-testid="prepare">{docs.map((d) => d.id).join(",")}</div>,
}));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/events",
  subscribeToEvents: () => ({ close() {} }),
}));

function sdoc(id: string, ready: number, total: number, over: Partial<StorageDoc> = {}): StorageDoc {
  return {
    doc_id: id, title: `Book ${id}`, total_bytes: 1_000_000, audio_bytes: 1_000_000, exports_bytes: 0,
    downloaded: false, exports: [],
    voices: [{ engine_id: "kokoro", voice_id: "af_heart", chunks_ready: ready, chunks_total: total, bytes: 1_000_000 }],
    ...over,
  };
}

const kokoro = { id: "kokoro", display_name: "Kokoro", voices: [{ id: "af_heart", name: "Heart" }] } as unknown as Engine;

describe("OnDiskTab", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    state.engines = [kokoro];
    state.documents = [
      { id: "a", title: "Book a", author: "Ann", has_cover: false, deleted_at: null },
      { id: "b", title: "Book b", author: null, has_cover: false, deleted_at: null },
      { id: "c", title: "Book c", author: null, has_cover: false, deleted_at: null },
      { id: "d", title: "Book d", author: null, has_cover: false, deleted_at: null },
    ];
    state.generation = { items: [{ doc_id: "b" }] };
    api.deleteDocAudio.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    root.unmount();
    container.remove();
  });

  it("sorts books into ready, partly prepared and made while listening", () => {
    const books = classify(
      [sdoc("a", 10, 10), sdoc("b", 4, 10), sdoc("c", 2, 10), sdoc("x", 0, 0, { audio_bytes: 0 })],
      new Set(["b"]),
    );
    expect(books.map((b) => [b.doc.doc_id, b.group])).toEqual([
      ["a", "ready"],
      ["b", "partial"],
      ["c", "listening"],
    ]);
    expect(books[1].fraction).toBe(0.4);
    // A downloaded book that stopped half way is partly prepared too.
    expect(classify([sdoc("c", 2, 10, { downloaded: true })], new Set())[0].group).toBe("partial");
  });

  it("lists exported audiobooks of books with no other audio, and deletes one after confirming", async () => {
    const exp = (job_id: string, bytes: number) => ({ job_id, format: "m4b", bytes });
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 600_000_000,
      docs: [
        sdoc("a", 0, 0, { audio_bytes: 0, exports_bytes: 200_000_000, voices: [], exports: [exp("j1", 200_000_000)] }),
        sdoc("b", 0, 0, { audio_bytes: 0, exports_bytes: 400_000_000, voices: [], exports: [exp("j2", 400_000_000)] }),
      ],
    } satisfies StorageAudio);
    await act(async () => root.render(<OnDiskTab header={() => null} currentDocId={null} onSelect={() => {}} />));
    expect(container.querySelectorAll(".disk-row")).toHaveLength(0);
    expect(container.querySelector(".disk-legend")!.textContent).toContain("Exported audiobooks");
    expect(container.textContent).toContain("the space above is exported audiobooks");
    const jobs = () => [...container.querySelectorAll(".disk-export")].map((r) => r.getAttribute("data-job-id"));
    expect(jobs()).toEqual(["j2", "j1"]);
    expect(container.querySelector('[data-job-id="j2"]')!.textContent).toContain("Book b");

    act(() => container.querySelector<HTMLButtonElement>('[aria-label="Delete the export of Book a"]')!.click());
    expect(api.deleteExport).not.toHaveBeenCalled();
    const confirm = [...container.querySelectorAll(".disk-export button")].find((b) => b.textContent === "Delete") as HTMLButtonElement;
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 400_000_000,
      docs: [sdoc("b", 0, 0, { audio_bytes: 0, exports_bytes: 400_000_000, voices: [], exports: [exp("j2", 400_000_000)] })],
    } satisfies StorageAudio);
    await act(async () => confirm.click());
    expect(api.deleteExport).toHaveBeenCalledWith("j1");
    expect(jobs()).toEqual(["j2"]);
  });

  it("describes a book by its complete voice, by name", () => {
    const doc = sdoc("a", 10, 10, {
      voices: [
        { engine_id: "kokoro", voice_id: "x1", chunks_ready: 3, chunks_total: 10, bytes: 1 },
        { engine_id: "kokoro", voice_id: "af_heart", chunks_ready: 10, chunks_total: 10, bytes: 1 },
      ],
    });
    const [b] = classify([doc], new Set());
    expect(b.group).toBe("ready");
    expect(voiceLabel(b.main!, [kokoro])).toBe("Kokoro · Heart");
    expect(voiceLabel({ ...b.main!, engine_id: "gone" }, [kokoro])).toBe("gone · af_heart");
  });

  it("shows the usage, a table sorted by size with a filter, and deletes audio after confirming", async () => {
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 3_000_000,
      docs: [
        sdoc("a", 10, 10),
        sdoc("b", 4, 10, { audio_bytes: 3_000_000 }),
        sdoc("c", 2, 10, { audio_bytes: 2_000_000 }),
      ],
    } satisfies StorageAudio);
    await act(async () => root.render(<OnDiskTab header={() => null} currentDocId={null} onSelect={() => {}} />));
    const legend = container.querySelector(".disk-legend")!.textContent ?? "";
    expect(legend).toContain("Ready");
    expect(legend).toContain("Partly prepared");
    expect(legend).toContain("From listening");
    expect(legend).toContain("1 book not prepared");
    // Biggest first.
    const ids = () => [...container.querySelectorAll(".disk-row")].map((r) => r.getAttribute("data-doc-id"));
    expect(ids()).toEqual(["b", "c", "a"]);
    const rowText = (id: string) => container.querySelector(`[data-doc-id="${id}"]`)!.textContent ?? "";
    expect(rowText("a")).toContain("Ann");
    expect(rowText("a")).toContain("Kokoro · Heart");
    expect(rowText("a")).toContain("Ready");
    expect(rowText("b")).toContain("40% · queued");

    const chip = (label: string) => [...container.querySelectorAll<HTMLButtonElement>(".collection-chip")].find((b) => b.textContent?.startsWith(label))!;
    act(() => chip("Ready").click());
    expect(ids()).toEqual(["a"]);
    expect(container.textContent).toContain("These play without waiting");
    act(() => chip("From listening").click());
    expect(ids()).toEqual(["c"]);
    expect(container.textContent).toContain("stays until you delete it");
    act(() => chip("All").click());

    const del = container.querySelector<HTMLButtonElement>('[aria-label="Delete audio for Book a"]')!;
    act(() => del.click());
    expect(api.deleteDocAudio).not.toHaveBeenCalled();
    const confirm = [...container.querySelectorAll("button")].find((b) => b.textContent === "Delete")!;
    // The row goes at once, before the delete (and the new listing) answer.
    let finish!: () => void;
    api.deleteDocAudio.mockImplementationOnce(() => new Promise<void>((r) => (finish = r)));
    act(() => confirm.click());
    expect(api.deleteDocAudio).toHaveBeenCalledWith("a");
    expect(ids()).toEqual(["b", "c"]);
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 5_000_000,
      docs: [sdoc("b", 4, 10, { audio_bytes: 3_000_000 }), sdoc("c", 2, 10, { audio_bytes: 2_000_000 })],
    } satisfies StorageAudio);
    await act(async () => finish());
    expect(ids()).toEqual(["b", "c"]);
  });

  it("doesn't call a book ready for audio in a voice it no longer plays", () => {
    const doc = sdoc("a", 10, 10, { plays: [{ engine_id: "kokoro", voice_id: "new", parts: 2 }], chunks_total: 10, unused_bytes: 5 });
    expect(classify([doc], new Set())[0]).toMatchObject({ group: "listening", fraction: 0.2 });
    expect(classify([{ ...doc, plays: [] }], new Set())[0]).toMatchObject({ group: "listening", fraction: 0 });
    const mixed = [{ engine_id: "kokoro", voice_id: "af_heart", parts: 6 }, { engine_id: "kokoro", voice_id: "new", parts: 4 }];
    expect(classify([{ ...doc, plays: mixed }], new Set())[0].group).toBe("ready");
  });

  it("shows a mixed book's voices and deletes only the audio it doesn't play", async () => {
    const plays = [
      { engine_id: "kokoro", voice_id: "af_heart", parts: 7 },
      { engine_id: "kokoro", voice_id: "gone", parts: 3 },
      { engine_id: "kokoro", voice_id: "rare", parts: 1 },
    ];
    expect(mixLabel(sdoc("a", 1, 1, { plays, chunks_total: 1000 }), [kokoro])).toBe("Heart <1%, Deleted voice <1%, Deleted voice <1%");
    expect(mixLabel(sdoc("a", 1, 1, { plays: plays.slice(0, 1), chunks_total: 10 }), [kokoro])).toBeNull();
    const doc = sdoc("a", 10, 10, { plays: plays.slice(0, 2), chunks_total: 10, unused_bytes: 400_000 });
    api.getStorageAudio.mockResolvedValue({ total_bytes: 1_000_000, docs: [doc, sdoc("b", 4, 10)] } satisfies StorageAudio);
    await act(async () => root.render(<OnDiskTab header={() => null} currentDocId={null} onSelect={() => {}} />));
    expect(container.querySelector('[data-doc-id="a"] .disk-voice')!.textContent).toBe("Heart 70%, Deleted voice 30%");
    expect(container.querySelectorAll(".disk-unused")).toHaveLength(1);
    act(() => container.querySelector<HTMLButtonElement>(".disk-unused")!.click());
    expect(api.deleteUnusedAudio).not.toHaveBeenCalled();
    api.deleteUnusedAudio.mockRejectedValueOnce(Object.assign(new Error("busy"), { status: 409 }));
    const confirm = () => container.querySelector<HTMLButtonElement>('[data-confirm="yes"]')!;
    await act(async () => confirm().click());
    expect(container.textContent).toContain("try again when that's done");
    act(() => container.querySelector<HTMLButtonElement>(".disk-unused")!.click());
    await act(async () => confirm().click());
    expect(api.deleteUnusedAudio).toHaveBeenLastCalledWith("a");
    expect(api.deleteDocAudio).not.toHaveBeenCalled();
  });

  it("puts a row back with the error when deleting fails", async () => {
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 1_000_000, docs: [sdoc("a", 10, 10)],
    } satisfies StorageAudio);
    api.deleteDocAudio.mockRejectedValueOnce(Object.assign(new Error("busy"), { status: 409 }));
    await act(async () => root.render(<OnDiskTab header={() => null} currentDocId={null} onSelect={() => {}} />));
    act(() => container.querySelector<HTMLButtonElement>('[aria-label="Delete audio for Book a"]')!.click());
    const confirm = [...container.querySelectorAll("button")].find((b) => b.textContent === "Delete")!;
    await act(async () => confirm.click());
    expect(container.querySelector('[data-doc-id="a"]')!.textContent).toContain("Stop playback first");
  });

  it("selects all shown books, then prepares or deletes them together", async () => {
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 3_000_000,
      docs: [sdoc("a", 10, 10), sdoc("b", 4, 10), sdoc("c", 2, 10)],
    } satisfies StorageAudio);
    await act(async () => root.render(<OnDiskTab header={() => null} currentDocId={null} onSelect={() => {}} />));
    expect(container.querySelector(".ui-action-bar")).toBeNull();
    const all = container.querySelector<HTMLInputElement>('[aria-label="Select all"]')!;
    act(() => all.click());
    expect(container.querySelector(".ui-action-bar")!.textContent).toContain("3 selected");
    act(() => container.querySelector<HTMLInputElement>('[aria-label="Select Book b"]')!.click());
    expect(container.querySelector(".ui-action-bar")!.textContent).toContain("2 selected");
    expect(container.querySelector<HTMLInputElement>('[aria-label="Select all"]')!.indeterminate).toBe(true);

    const button = (label: string) => [...container.querySelectorAll<HTMLButtonElement>(".ui-action-bar button")].find((b) => b.textContent === label)!;
    act(() => button("Prepare…").click());
    expect(container.querySelector('[data-testid="prepare"]')!.textContent).toBe("a,c");

    act(() => button("Delete audio").click());
    expect(container.querySelector(".ui-action-bar")!.textContent).toContain("from 2 books?");
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 1_000_000, docs: [sdoc("b", 4, 10)],
    } satisfies StorageAudio);
    await act(async () => button("Delete").click());
    expect(api.deleteDocAudio).toHaveBeenCalledWith("a");
    expect(api.deleteDocAudio).toHaveBeenCalledWith("c");
    expect([...container.querySelectorAll(".disk-row")].map((r) => r.getAttribute("data-doc-id"))).toEqual(["b"]);
    expect(container.querySelector(".ui-action-bar")).toBeNull();
  });

  it("keeps books on a drive that isn't connected apart, and filters all by drive", async () => {
    const place = (id: string, available = true) => ({
      id, name: id, path: `/x/${id}`, is_default: false, available, same_drive_as: null, free_bytes: null, total_bytes: null, books: 1,
    });
    api.getStorageLocations.mockResolvedValue({ locations: [place("internal"), place("hdd", false), place("usb")], moves: [] });
    const exp = (job_id: string) => [{ job_id, format: "m4b" as const, bytes: 5_000_000 }];
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 11_000_000,
      docs: [
        sdoc("a", 10, 10, { location_id: "internal", exports: exp("j1") }),
        sdoc("b", 0, 0, { location_id: "hdd", away: true, audio_bytes: 0, voices: [] }),
        sdoc("c", 0, 0, { location_id: "usb", audio_bytes: 0, voices: [], exports: exp("j2") }),
      ],
    } satisfies StorageAudio);
    await act(async () => root.render(<OnDiskTab header={() => null} currentDocId={null} onSelect={() => {}} />));
    const chips = () => [...container.querySelectorAll(".disk-filter button")].map((b) => b.textContent);
    const exports = () => [...container.querySelectorAll<HTMLElement>(".disk-export")].map((e) => e.dataset.jobId);
    const only = (name: string) =>
      act(async () => [...container.querySelectorAll<HTMLButtonElement>(".storage-place-name button")].find((b) => b.textContent === name)!.click());
    expect(chips()).toEqual(["All2", "Ready1", "Not connected1"]);
    expect(container.querySelector(".disk-legend")!.textContent).not.toContain("Not connected");
    const bin = (id: string) => container.querySelector<HTMLButtonElement>(`[data-doc-id="${id}"] .disk-delete`)!;
    expect([bin("a").disabled, bin("b").disabled]).toEqual([false, true]);
    await only("usb");
    expect(chips()).toEqual(["All0"]);
    expect(exports()).toEqual(["j2"]);
    expect(container.textContent).toContain("Only exported audiobooks on usb.");
    await only("internal");
    expect(chips()).toEqual(["All1", "Ready1"]);
    expect(exports()).toEqual(["j1"]);
    api.getStorageLocations.mockResolvedValue({ locations: [], moves: [] });
  });
});
