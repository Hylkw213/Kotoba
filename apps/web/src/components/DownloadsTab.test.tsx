import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StorageAudio } from "../api/types";
import { DownloadsTab, expiryLabel, formatBytes } from "./DownloadsTab";

const h = vi.hoisted(() => ({
  getStorageAudio: vi.fn(),
  deleteDocAudio: vi.fn(),
  handlers: {} as Record<string, () => void>,
}));

vi.mock("../api/client", () => ({
  getStorageAudio: () => h.getStorageAudio(),
  deleteDocAudio: (id: string) => h.deleteDocAudio(id),
  docCoverUrl: (id: string) => `/api/docs/${id}/cover`,
}));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: (_u: string, handlers: Record<string, () => void>) => {
    h.handlers = handlers;
    return { close: () => undefined };
  },
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (sel: (s: unknown) => unknown) =>
    sel({
      engines: [{ id: "kokoro", voices: [{ id: "af_heart", name: "Heart" }] }],
      documents: [{ id: "d1", has_cover: true }],
    }),
}));

function payload(over: Partial<StorageAudio> = {}): StorageAudio {
  return {
    total_bytes: 5_000_000,
    keep_synthesized_audio: false,
    audio_retention_days: 7,
    docs: [
      {
        doc_id: "d1",
        title: "Moby Dick",
        total_bytes: 5_000_000,
        audio_bytes: 3_000_000,
        exports_bytes: 2_000_000,
        last_used_at: null,
        expires_at: new Date(Date.now() + 3 * 86_400_000 - 60_000).toISOString(),
        voices: [{ engine_id: "kokoro", voice_id: "af_heart", chunks_ready: 120, chunks_total: 400, bytes: 3_000_000 }],
        exports: [{ job_id: "j", format: "m4b", bytes: 2_000_000 }],
      },
    ],
    ...over,
  };
}

describe("DownloadsTab", () => {
  let root: Root;
  let container: HTMLDivElement;
  const onSelect = vi.fn();

  const mount = async () => {
    await act(async () => root.render(<DownloadsTab currentDocId={null} onSelect={onSelect} />));
  };
  const btn = (text: string) =>
    [...container.querySelectorAll("button")].find((b) => b.textContent === text)!;

  beforeEach(() => {
    h.getStorageAudio.mockReset().mockResolvedValue(payload());
    h.deleteDocAudio.mockReset().mockResolvedValue(undefined);
    onSelect.mockClear();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("uses plain language for empty, complete and unknown-voice audio", async () => {
    const p = payload();
    p.docs[0].voices = [
      { engine_id: "kokoro", voice_id: "af_heart", chunks_ready: 0, chunks_total: 400, bytes: 0 },
      { engine_id: "kokoro", voice_id: "zz_unknown", chunks_ready: 400, chunks_total: 400, bytes: 1 },
    ];
    h.getStorageAudio.mockResolvedValue(p);
    await mount();
    const metas = [...container.querySelectorAll(".downloads-meta")].map((e) => e.textContent);
    expect(metas).toContain("Heart · Audio not made yet");
    expect(metas).toContain("Audio ready");
    expect(container.textContent).not.toContain("zz_unknown");
    expect(container.textContent).not.toContain("synthesized");
  });

  it("renders a row per book", async () => {
    await mount();
    const t = container.textContent!;
    expect(t).toContain("Moby Dick");
    expect(t).toContain("Heart · 30% of audio made");
    expect(t).toContain("4.8 MB");
    expect(t).toContain("Removed in 3 days");
    expect(t).toContain("includes m4b export");
    await act(async () => btn("Moby Dick").click());
    expect(onSelect).toHaveBeenCalledWith("d1");
  });

  it("says Kept when keeping audio", async () => {
    h.getStorageAudio.mockResolvedValue(payload({ keep_synthesized_audio: true }));
    await mount();
    expect(container.textContent).toContain("Kept on this computer");
    expect(container.textContent).not.toContain("Removed in");
  });

  it("shows the empty state", async () => {
    h.getStorageAudio.mockResolvedValue(payload({ total_bytes: 0, docs: [] }));
    await mount();
    expect(container.textContent).toContain("No audio stored on this computer.");
  });

  it("confirms inline, deletes and refreshes", async () => {
    await mount();
    await act(async () => btn("Delete audio").click());
    expect(h.deleteDocAudio).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Delete audio?");
    h.getStorageAudio.mockResolvedValue(payload({ total_bytes: 0, docs: [] }));
    await act(async () => btn("Yes").click());
    expect(h.deleteDocAudio).toHaveBeenCalledWith("d1");
    expect(container.textContent).toContain("No audio stored on this computer.");
  });

  it("can cancel the confirm", async () => {
    await mount();
    await act(async () => btn("Delete audio").click());
    await act(async () => btn("No").click());
    expect(h.deleteDocAudio).not.toHaveBeenCalled();
    expect(btn("Delete audio")).toBeTruthy();
  });

  it("shows 'Stop playback first' on 409", async () => {
    h.deleteDocAudio.mockRejectedValue(Object.assign(new Error("conflict"), { status: 409 }));
    await mount();
    await act(async () => btn("Delete audio").click());
    await act(async () => btn("Yes").click());
    expect(container.textContent).toContain("Stop playback first");
  });

  it("refreshes (throttled) on storage.changed", async () => {
    vi.useFakeTimers();
    try {
      await mount();
      expect(h.getStorageAudio).toHaveBeenCalledTimes(1);
      h.getStorageAudio.mockResolvedValue(payload({ total_bytes: 0, docs: [] }));
      await act(async () => {
        h.handlers["storage.changed"]();
        h.handlers["storage.changed"]();
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(h.getStorageAudio).toHaveBeenCalledTimes(2);
      expect(container.textContent).toContain("No audio stored on this computer.");
    } finally {
      vi.useRealTimers();
    }
  });

  it("formats sizes and expiry", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    const d = payload().docs[0];
    expect(expiryLabel({ ...d, expires_at: new Date(Date.now() - 1000).toISOString() }, false)).toBe("Removed soon");
  });
});
