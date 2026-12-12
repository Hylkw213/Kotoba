import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Engine, StorageAudio, StorageDoc } from "../api/types";
import { OnDiskTab, classify, voiceLabel } from "./OnDiskTab";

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
  docCoverUrl: (id: string) => `/c/${id}`,
}));
vi.mock("../api/client", () => api);
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/events",
  subscribeToEvents: () => ({ close() {} }),
}));

function sdoc(id: string, ready: number, total: number, over: Partial<StorageDoc> = {}): StorageDoc {
  return {
    doc_id: id, title: `Book ${id}`, total_bytes: 1_000_000, audio_bytes: 1_000_000, exports_bytes: 0,
    last_used_at: null, expires_at: null, downloaded: false, exports: [],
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

  it("shows totals, sections, and deletes audio after confirming", async () => {
    api.getStorageAudio.mockResolvedValue({
      total_bytes: 3_000_000, keep_synthesized_audio: false, audio_retention_days: 7,
      docs: [sdoc("a", 10, 10), sdoc("b", 4, 10), sdoc("c", 2, 10)],
    } satisfies StorageAudio);
    await act(async () => root.render(<OnDiskTab header={() => null} currentDocId={null} onSelect={() => {}} />));
    const text = container.textContent ?? "";
    expect(text).toContain("1 ready · 1 partly prepared · 1 from listening · 1 not prepared");
    expect(container.querySelector('[aria-label="Ready"]')!.textContent).toContain("Ann · Kokoro · Heart · Ready");
    expect(container.querySelector('[aria-label="Partly prepared"]')!.textContent).toContain("40% prepared · in the queue");
    expect(container.querySelector('[aria-label="Made while listening"]')!.textContent).toContain("20% made while listening");

    const del = container.querySelector<HTMLButtonElement>('[aria-label="Delete audio for Book a"]')!;
    act(() => del.click());
    expect(api.deleteDocAudio).not.toHaveBeenCalled();
    const confirm = [...container.querySelectorAll("button")].find((b) => b.textContent === "Delete")!;
    await act(async () => confirm.click());
    expect(api.deleteDocAudio).toHaveBeenCalledWith("a");
  });
});
