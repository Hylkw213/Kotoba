import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../../src/api/types";
import type { BookCoverageResult, DownloadDeps, DownloadOptions, DownloadOutcome } from "../offline/download";
import { DownloadButton } from "./DownloadButton";

/**
 * `DownloadButton` is a thin React wrapper: every real decision (URL
 * marking, verification, coverage math, resume) lives in `offline/
 * download.ts` and is tested there (`download.test.ts`). This file only
 * covers the component's OWN logic: wiring `getBookCoverage`'s result to
 * the label/progress it renders, starting/cancelling `downloadBook` via
 * an `AbortController`, and the "stale -> start fresh" escape hatch --
 * so `openDownloadDeps`/`getBookCoverage`/`downloadBook`/
 * `clearBookDownload` are all mocked (no real `caches`/`indexedDB`, which
 * jsdom doesn't implement anyway). `tripleFromDocument`/
 * `describeChapterCoverage` are kept real via `importOriginal` -- they're
 * pure and already covered by `download.test.ts`; re-faking them here
 * would just duplicate that coverage with less fidelity.
 */

const mockDeps = { marker: "fake-deps" } as unknown as DownloadDeps;

const mocks = vi.hoisted(() => ({
  openDownloadDeps: vi.fn(),
  getBookCoverage: vi.fn(),
  downloadBook: vi.fn(),
  clearBookDownload: vi.fn(),
}));

vi.mock("../offline/download", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../offline/download")>();
  return {
    ...actual,
    openDownloadDeps: mocks.openDownloadDeps,
    getBookCoverage: mocks.getBookCoverage,
    downloadBook: mocks.downloadBook,
    clearBookDownload: mocks.clearBookDownload,
  };
});

function testDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-1",
    title: "Foundation",
    filename: "foundation.pdf",
    format: "pdf",
    page_count: 10,
    status: "ready",
    error: null,
    created_at: "2026-09-08T12:00:00Z",
    engine_id: "kokoro",
    voice_id: "af_heart",
    speed: 1.0,
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    position_sentence_id: null,
    position_offset_s: 0,
    total_words: null,
    library_book_id: null,
    has_cover: false,
    reading_progress: null,
    background_synthesis: false,
    finished: false,
    deleted_at: null,
    ...overrides,
  };
}

function makeCoverage(overrides: Partial<BookCoverageResult> = {}): BookCoverageResult {
  return {
    triple: { engineId: "kokoro", voiceId: "af_heart", speed: 1.0 },
    stale: false,
    downloadState: "downloading",
    coverage: {
      totalChunks: 10,
      downloadedChunks: 4,
      fraction: 0.4,
      chapters: [
        { chapterId: "ch1", index: 0, title: "Ch 1", total: 4, downloaded: 4, complete: true },
        { chapterId: "ch2", index: 1, title: "Ch 2", total: 6, downloaded: 0, complete: false },
      ],
    },
    ...overrides,
  };
}

describe("DownloadButton", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    mocks.openDownloadDeps.mockReset().mockResolvedValue(mockDeps);
    mocks.getBookCoverage.mockReset().mockResolvedValue(null);
    mocks.downloadBook.mockReset();
    mocks.clearBookDownload.mockReset().mockResolvedValue(undefined);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  async function render(doc: Document) {
    await act(async () => {
      root.render(<DownloadButton doc={doc} />);
    });
    // Flush the coverage-loading microtask chain.
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
  }

  it("shows 'Download for offline' with no prior coverage", async () => {
    await render(testDoc());
    const button = container.querySelector<HTMLButtonElement>(".mobile-download-button")!;
    expect(button.textContent).toBe("Download for offline");
    expect(container.querySelector(".mobile-download-status")?.textContent).toContain("Not downloaded");
  });

  it("shows real coverage (percent + chapter range) when some chunks are already downloaded", async () => {
    mocks.getBookCoverage.mockResolvedValue(makeCoverage());
    await render(testDoc());
    const status = container.querySelector(".mobile-download-status")!.textContent!;
    expect(status).toContain("40%");
    expect(status).toContain("Chapters 1-1 of 2");
    expect(container.querySelector<HTMLButtonElement>(".mobile-download-button")!.textContent).toBe(
      "Resume download",
    );
  });

  it("flags a stale book and offers 'Start fresh'", async () => {
    mocks.getBookCoverage.mockResolvedValue(makeCoverage({ stale: true }));
    await render(testDoc());
    expect(container.querySelector(".mobile-download-stale")).not.toBeNull();
    expect(container.querySelector(".mobile-download-refresh")).not.toBeNull();
  });

  it("refuses to start (with a visible message) when the doc has no engine/voice configured", async () => {
    await render(testDoc({ engine_id: null, voice_id: null }));
    const button = container.querySelector<HTMLButtonElement>(".mobile-download-button")!;
    await act(async () => {
      button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(mocks.downloadBook).not.toHaveBeenCalled();
    expect(container.querySelector(".mobile-download-error")?.textContent).toMatch(/engine and voice/);
  });

  // Reported from a phone: "the bar increases but the number is stuck at
  // 9%". The bar reads live progress; the status line read `coverage`,
  // which is only recomputed on mount and after a run finishes, so it
  // stayed frozen at the value it had when the run started.
  it("shows LIVE progress in the status line during a run, not the coverage it started from", async () => {
    mocks.getBookCoverage.mockResolvedValue({
      coverage: { fraction: 0.09, totalChunks: 100, downloadedChunks: 9, chapters: [] },
      stale: false,
    } as unknown as BookCoverageResult);

    let capturedOnProgress: DownloadOptions["onProgress"];
    mocks.downloadBook.mockImplementation(
      (_docId: string, _deps: DownloadDeps, opts: DownloadOptions) =>
        new Promise<DownloadOutcome>(() => {
          capturedOnProgress = opts.onProgress;
        }),
    );

    await render(testDoc());
    // Before starting, the honest cache-derived number is what shows.
    expect(container.querySelector(".mobile-download-status")?.textContent).toMatch(/9% downloaded/);

    await act(async () => {
      container
        .querySelector<HTMLButtonElement>(".mobile-download-button")!
        .dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    await act(async () => {
      capturedOnProgress?.({ phase: "downloading", chunksDownloaded: 42, chunksTotal: 100, bytesDownloaded: 999 });
    });

    const status = container.querySelector(".mobile-download-status")?.textContent ?? "";
    expect(status).toMatch(/42% downloaded/);
    expect(status).toMatch(/42 of 100 sections/);
    expect(status).not.toMatch(/9% downloaded/);
  });

  it("starts downloadBook with an AbortController, and cancel aborts it", async () => {
    let capturedSignal: AbortSignal | undefined;
    let capturedOnProgress: DownloadOptions["onProgress"];
    mocks.downloadBook.mockImplementation(
      (_docId: string, _deps: DownloadDeps, opts: DownloadOptions) =>
        new Promise<DownloadOutcome>((resolve) => {
          capturedSignal = opts.signal;
          capturedOnProgress = opts.onProgress;
          opts.signal?.addEventListener("abort", () => {
            resolve({ ok: false, state: "paused", chunksDownloaded: 1, chunksTotal: 10, error: "cancelled" });
          });
        }),
    );

    await render(testDoc());
    const button = container.querySelector<HTMLButtonElement>(".mobile-download-button")!;
    await act(async () => {
      button.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });

    expect(mocks.downloadBook).toHaveBeenCalledTimes(1);
    expect(mocks.downloadBook.mock.calls[0][0]).toBe("doc-1");
    expect(capturedSignal?.aborted).toBe(false);

    // Progress callback updates the visible phase/progress bar.
    await act(async () => {
      capturedOnProgress?.({ phase: "downloading", chunksDownloaded: 3, chunksTotal: 10, bytesDownloaded: 100 });
    });
    expect(container.querySelector<HTMLButtonElement>(".mobile-download-button")!.textContent).toBe("Cancel");
    const fill = container.querySelector<HTMLElement>(".mobile-download-progress-fill");
    expect(fill?.style.width).toBe("30%");

    await act(async () => {
      container.querySelector<HTMLButtonElement>(".mobile-download-button")!.dispatchEvent(
        new MouseEvent("click", { bubbles: true }),
      );
    });
    expect(capturedSignal?.aborted).toBe(true);
  });

  it("'Start fresh' clears the download then starts a new one", async () => {
    mocks.getBookCoverage.mockResolvedValue(makeCoverage({ stale: true }));
    mocks.downloadBook.mockResolvedValue({ ok: true, state: "downloading", chunksDownloaded: 0, chunksTotal: 10 });
    await render(testDoc());

    const refreshButton = container.querySelector<HTMLButtonElement>(".mobile-download-refresh")!;
    await act(async () => {
      refreshButton.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });

    expect(mocks.clearBookDownload).toHaveBeenCalledWith("doc-1", mockDeps);
    expect(mocks.downloadBook).toHaveBeenCalled();
  });
});
