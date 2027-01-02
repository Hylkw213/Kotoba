import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import type { Chunk, Document, DocumentText } from "../api/types";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { ExportDialog, findMatchingExport } from "./ExportDialog";
import type { ExportListItem, ExportListStatus } from "../api/exports";

function item(overrides: Partial<ExportListItem> = {}): ExportListItem {
  return {
    job_id: "job-1",
    status: "done",
    progress: 100,
    message: null,
    format: "m4b",
    engine_id: "kokoro",
    voice_id: "heart",
    speed: 1.0,
    include_skippable: false,
    size_bytes: 1024,
    filename: "book.m4b",
    created_at: new Date().toISOString(),
    finished_at: new Date().toISOString(),
    download_url: "/api/exports/job-1/download",
    progress_snapshot: null,
    ...overrides,
  };
}

const SETTINGS = { format: "m4b" as const, includeSkippable: false, engineId: "kokoro", voiceId: "heart", chapterIds: null };

describe("findMatchingExport", () => {
  it("finds a done export matching format/skippable/engine/voice", () => {
    const done = item({ status: "done" });
    expect(findMatchingExport([done], SETTINGS)).toBe(done);
  });

  it("ignores an export with a different format", () => {
    const mp3 = item({ status: "done", format: "mp3" });
    expect(findMatchingExport([mp3], SETTINGS)).toBeNull();
  });

  it("ignores an export with different include_skippable", () => {
    const withCaptions = item({ status: "done", include_skippable: true });
    expect(findMatchingExport([withCaptions], SETTINGS)).toBeNull();
  });

  it("ignores an export at a different engine/voice", () => {
    const otherVoice = item({ status: "done", voice_id: "other" });
    expect(findMatchingExport([otherVoice], SETTINGS)).toBeNull();
  });

  it("tells a mixed book's exports apart from those in one voice", () => {
    const one = item();
    const asHeard = item({ mix_id: "m1" });
    expect(findMatchingExport([one, asHeard], { ...SETTINGS, mixId: "m1" })).toBe(asHeard);
    expect(findMatchingExport([one, asHeard], SETTINGS)).toBe(one);
    expect(findMatchingExport([one, asHeard], { ...SETTINGS, mixId: "m2" })).toBeNull();
  });

  it("ignores failed and missing exports -- those don't block starting a fresh one", () => {
    const failed = item({ status: "failed" as ExportListStatus, download_url: null });
    const missing = item({ status: "missing" as ExportListStatus });
    expect(findMatchingExport([failed], SETTINGS)).toBeNull();
    expect(findMatchingExport([missing], SETTINGS)).toBeNull();
  });

  it("ignores one whose file went to the phone -- there is nothing here to download", () => {
    expect(findMatchingExport([item({ download_url: null })], SETTINGS)).toBeNull();
  });

  it("matches a running, pending, or cancelled export too", () => {
    expect(findMatchingExport([item({ status: "running", download_url: null })], SETTINGS)?.status).toBe("running");
    expect(findMatchingExport([item({ status: "pending", download_url: null })], SETTINGS)?.status).toBe("pending");
    expect(findMatchingExport([item({ status: "cancelled", download_url: null })], SETTINGS)?.status).toBe(
      "cancelled",
    );
  });

  it("prefers a done match over a running/cancelled one for the same settings", () => {
    const cancelled = item({ job_id: "job-1", status: "cancelled", download_url: null });
    const done = item({ job_id: "job-2", status: "done" });
    expect(findMatchingExport([cancelled, done], SETTINGS)).toBe(done);
    expect(findMatchingExport([done, cancelled], SETTINGS)).toBe(done);
  });

  it("only matches an export of the same chapters", () => {
    const whole = item({ job_id: "whole" });
    const part = item({ job_id: "part", chapter_ids: ["c3", "c4"], chapters_label: "Chapters 3-4" });
    expect(findMatchingExport([part, whole], SETTINGS)).toBe(whole);
    expect(findMatchingExport([part], SETTINGS)).toBeNull();
    expect(findMatchingExport([whole, part], { ...SETTINGS, chapterIds: ["c3", "c4"] })).toBe(part);
    expect(findMatchingExport([whole, part], { ...SETTINGS, chapterIds: ["c3"] })).toBeNull();
  });

  it("ignores one made before the book's text, language or skipped parts changed", () => {
    const old = item({ job_id: "old", outdated: true });
    expect(findMatchingExport([old], SETTINGS)).toBeNull();
    const now = item({ job_id: "now", status: "cancelled", outdated: false });
    expect(findMatchingExport([old, now], SETTINGS)).toBe(now);
  });

  it("returns null when there is nothing matching", () => {
    expect(findMatchingExport([], SETTINGS)).toBeNull();
  });
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("../api/client", () => ({ createExport: vi.fn(), getJob: vi.fn(), getMixedVoices: vi.fn() }));
vi.mock("../api/sse", () => ({ docEventsUrl: () => "", subscribeToEvents: () => ({ close: () => undefined }) }));
vi.mock("./ExportsPanel", () => ({ ExportsPanel: () => null }));

/** Cover (before the book's start), three chapters of two chunks, and a
 * chapter with only a footnote. Offsets run through the whole document. */
function book(): { text: DocumentText; chunks: Chunk[] } {
  const titles = ["Cover", "One", "Two", "Three", "Notes"];
  const chunks: Chunk[] = [];
  const blocks = titles.map((_, c) => {
    const start = c * 100;
    for (let n = 0; n < 2; n++) {
      chunks.push({
        id: `k${c}${n}`,
        index: chunks.length,
        chapter_id: `c${c}`,
        block_id: `b${c}`,
        sentence_ids: [`b${c}:s${n}`],
        char_start: start + n * 50,
        char_end: start + n * 50 + 49,
      } as Chunk);
    }
    const footnote = c === 4;
    return {
      id: `b${c}`,
      chapter_id: `c${c}`,
      kind: footnote ? "footnote" : "text",
      page: c,
      skippable: footnote,
      text: "x".repeat(99),
      char_start: start,
      char_end: start + 99,
      sentences: [],
    };
  });
  const chapters = titles.map((title, c) => ({ id: `c${c}`, index: c, title, level: 1, start_page: c, block_ids: [`b${c}`] }));
  return { text: { title: "Alice", page_count: 5, chapters, blocks } as DocumentText, chunks };
}

describe("ExportDialog chapters", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    vi.mocked(api.createExport).mockReset().mockResolvedValue({ job_id: "j", resumed_from: null });
    vi.mocked(api.getMixedVoices).mockReset().mockResolvedValue({ mix_id: null } as never);
    vi.mocked(api.getJob).mockReset().mockResolvedValue({ id: "j", status: "running" } as never);
    useReaderStore.setState({
      ...book(),
      engines: [],
      currentDoc: {
        id: "d", title: "Alice", engine_id: "other", voice_id: "v", total_words: 1000,
        start_chapter_id: "c1", start_sentence_id: "b1:s0", skip_references: true,
      } as Document,
    });
    // 10 minutes per chunk; chapter Three has no audio yet.
    useAudioStore.setState({ chunkDurationsS: [600, 600, 600, 600, 600, 600, null, null, 600, 600] });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => root.render(<ExportDialog onClose={() => undefined} />));
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  const rows = () => Array.from(container.querySelectorAll<HTMLLabelElement>(".export-chapters-list label"));
  const start = () => container.querySelector<HTMLButtonElement>("button.export-start")!;
  const click = (el: HTMLElement) => act(async () => el.click());

  it("lists the chapters that would be read, all selected, and exports the whole book", async () => {
    expect(rows().map((r) => r.querySelector(".export-chapters-title")!.textContent)).toEqual(["1. One", "2. Two", "3. Three"]);
    expect(rows().every((r) => r.querySelector("input")!.checked)).toBe(true);
    await click(start());
    expect(vi.mocked(api.createExport).mock.calls).toEqual([["d", { format: "m4b", include_skippable: false }]]);
  });

  it("asks how to export a book in several voices", async () => {
    vi.mocked(api.getMixedVoices).mockResolvedValue({ mix_id: "m", remake_parts: 3, remake_seconds: 60 } as never);
    await act(async () => root.render(<ExportDialog key="mixed" onClose={() => undefined} />));
    const radios = Array.from(container.querySelectorAll<HTMLInputElement>('input[name="export-voice"]'));
    expect(radios.map((r) => r.checked)).toEqual([true, false]);
    await click(radios[1]);
    expect(container.textContent).toContain("3 parts are made again");
    await click(start());
    expect(vi.mocked(api.createExport).mock.calls).toEqual([["d", { format: "m4b", include_skippable: false, one_voice: true }]]);
  });

  it("sends only the selected chapters, in book order, and shows their length", async () => {
    await click(rows()[2]);
    expect(container.querySelector(".export-estimate")!.textContent).toBe("40 min of audio · about 1 min to export");
    await click(rows()[0]);
    expect(container.querySelector(".export-estimate")!.textContent).toContain("20 min of audio");
    await click(rows()[0]);
    await click(start());
    expect(vi.mocked(api.createExport).mock.calls).toEqual([
      ["d", { format: "m4b", include_skippable: false, chapter_ids: ["c1", "c2"] }],
    ]);
  });

  it("says why an export can't start, without the error's class name", async () => {
    vi.mocked(api.createExport).mockRejectedValue(Object.assign(new Error("The disk is full"), { name: "ApiError" }));
    await click(start());
    expect(container.querySelector(".ui-error-text")?.textContent).toBe("The disk is full");
  });

  it("can't export an empty selection", async () => {
    const none = Array.from(container.querySelectorAll("button")).find((b) => b.textContent === "Select none")!;
    await click(none);
    expect(start().disabled).toBe(true);
    expect(container.textContent).toContain("Select at least one chapter");
  });
});
