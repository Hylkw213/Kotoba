import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StorageAudio, StorageDoc } from "../api/types";
import { useReaderStore } from "../store/reader";
import { StorageAudioList, expiryLabel, formatBytes } from "./StorageAudioList";

const h = vi.hoisted(() => ({
  getStorageAudio: vi.fn(),
  deleteDocAudio: vi.fn(),
  handlers: {} as Record<string, () => void>,
}));

vi.mock("../api/client", () => ({
  getStorageAudio: () => h.getStorageAudio(),
  deleteDocAudio: (id: string) => h.deleteDocAudio(id),
}));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: (_u: string, handlers: Record<string, () => void>) => {
    h.handlers = handlers;
    return { close: () => undefined };
  },
}));

function doc(over: Partial<StorageDoc>): StorageDoc {
  return {
    doc_id: "d1",
    title: "Moby Dick",
    total_bytes: 13_000_000,
    audio_bytes: 13_000_000,
    exports_bytes: 0,
    last_used_at: null,
    expires_at: null,
    downloaded: true,
    voices: [],
    exports: [],
    ...over,
  };
}
function payload(docs: StorageDoc[] = [doc({})], over: Partial<StorageAudio> = {}): StorageAudio {
  return { total_bytes: 2_400_000_000, keep_synthesized_audio: false, audio_retention_days: 7, docs, ...over };
}

describe("StorageAudioList", () => {
  let root: Root;
  let container: HTMLDivElement;
  const mount = async () => act(async () => root.render(<StorageAudioList />));
  const btn = (text: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === text)!;

  beforeEach(() => {
    h.getStorageAudio.mockReset().mockResolvedValue(payload());
    h.deleteDocAudio.mockReset().mockResolvedValue(undefined);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("lists per-book size, Prepared vs audio made while listening, and the total", async () => {
    h.getStorageAudio.mockResolvedValue(
      payload([
        doc({}),
        doc({
          doc_id: "r1",
          title: "Cached",
          downloaded: false,
          audio_bytes: 3_000_000,
          expires_at: new Date(Date.now() + 4 * 86_400_000 - 60_000).toISOString(),
        }),
      ]),
    );
    await mount();
    const rows = [...container.querySelectorAll(".storage-audio-row")].map((r) => r.textContent);
    expect(rows[0]).toContain("Moby Dick");
    expect(rows[0]).toContain("Prepared");
    expect(rows[0]).toContain("12 MB");
    expect(rows[1]).toContain("Audio made while listening · Removed in 4 days");
    expect(rows[1]).toContain("2.9 MB");
    expect(container.querySelector(".storage-audio-total")!.textContent).toBe("2.2 GB on this computer");
  });

  it("labels a queued, partly done book 'In the queue · N% prepared', not Prepared", async () => {
    const item = (fraction: number) => ({ doc_id: "d1", fraction }) as never;
    useReaderStore.setState({ generation: { items: [item(0.047)] } as never });
    try {
      await mount();
      const row = container.querySelector(".storage-audio-row")!.textContent!;
      expect(row).toContain("In the queue · 4% prepared");
      expect(row).not.toMatch(/(^|[^a-z])Prepared$|Prepared12/);
    } finally {
      useReaderStore.setState({ generation: null });
    }
  });

  it("Delete audio confirms inline, then deletes and refreshes", async () => {
    await mount();
    await act(async () => btn("Delete audio").click());
    expect(h.deleteDocAudio).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Delete audio? You can prepare it again later.");
    await act(async () => btn("Cancel").click());
    expect(container.textContent).not.toContain("You can prepare it again later");
    await act(async () => btn("Delete audio").click());
    h.getStorageAudio.mockResolvedValue(payload([]));
    await act(async () => btn("Delete").click());
    expect(h.deleteDocAudio).toHaveBeenCalledWith("d1");
    expect(container.textContent).toContain("No audio is stored on this computer.");
  });

  it("shows 'Stop playback first' on 409", async () => {
    h.deleteDocAudio.mockRejectedValue(Object.assign(new Error("conflict"), { status: 409 }));
    await mount();
    await act(async () => btn("Delete audio").click());
    await act(async () => btn("Delete").click());
    expect(container.textContent).toContain("Stop playback first");
  });

  it("re-reads on storage.changed", async () => {
    vi.useFakeTimers();
    try {
      await mount();
      expect(h.getStorageAudio).toHaveBeenCalledTimes(1);
      await act(async () => {
        h.handlers["storage.changed"]();
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(h.getStorageAudio).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("formats sizes and expiry", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    const d = doc({ expires_at: new Date(Date.now() - 1000).toISOString() });
    expect(expiryLabel(d, false)).toBe("Removed soon");
    expect(expiryLabel(doc({ expires_at: null }), false)).toBe("");
    expect(expiryLabel(d, true)).toBe("Kept on this computer");
  });
});
