import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../../src/api/types";
import type { BookCoverageResult } from "../offline/download";
import { Preflight } from "./Preflight";

/**
 * `Preflight` re-checks, on open, every precondition the plan's
 * "Reachability" section lists (SW controlling, storage persisted, shell
 * cached) plus real per-book coverage -- all against browser APIs jsdom
 * doesn't implement (`navigator.serviceWorker`, `navigator.storage`,
 * `caches`), so those are faked directly on the global objects per test,
 * and `offline/db`/`offline/download`'s impure functions are mocked the
 * same way `DownloadButton.test.tsx` mocks `offline/download`. Pure
 * helpers (`describeChapterCoverage`, `isShellCacheName`) stay real via
 * `importOriginal`.
 */

const readerState = { documents: [] as Document[] };

vi.mock("../../src/store/reader", () => ({
  useReaderStore: (selector: (s: typeof readerState) => unknown) => selector(readerState),
}));

const dbMocks = vi.hoisted(() => ({
  openDb: vi.fn(),
  listManifests: vi.fn(),
}));
vi.mock("../offline/db", () => ({
  openDb: dbMocks.openDb,
  listManifests: dbMocks.listManifests,
}));

const downloadMocks = vi.hoisted(() => ({
  openDownloadDeps: vi.fn(),
  getBookCoverage: vi.fn(),
}));
vi.mock("../offline/download", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../offline/download")>();
  return {
    ...actual,
    openDownloadDeps: downloadMocks.openDownloadDeps,
    getBookCoverage: downloadMocks.getBookCoverage,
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
    downloadState: "complete",
    coverage: {
      totalChunks: 10,
      downloadedChunks: 10,
      fraction: 1,
      chapters: [{ chapterId: "ch1", index: 0, title: "Ch 1", total: 10, downloaded: 10, complete: true }],
    },
    ...overrides,
  };
}

function installGoodShellCache(indexCached: boolean): { keys: ReturnType<typeof vi.fn> } {
  const cache = { match: vi.fn(async (url: string) => (indexCached && url === "/index.html" ? {} : undefined)) };
  const keys = vi.fn(async () => ["shell-v123"]);
  (globalThis as unknown as { caches: unknown }).caches = {
    keys,
    open: vi.fn(async () => cache),
  };
  return { keys };
}

function removeShellCache(): void {
  (globalThis as unknown as { caches: unknown }).caches = { keys: async () => [], open: async () => ({ match: async () => undefined }) };
}

describe("Preflight", () => {
  let root: Root;
  let container: HTMLDivElement;
  const onClose = vi.fn();

  beforeEach(() => {
    readerState.documents = [];
    dbMocks.openDb.mockReset().mockResolvedValue({});
    dbMocks.listManifests.mockReset().mockResolvedValue([]);
    downloadMocks.openDownloadDeps.mockReset().mockResolvedValue({});
    downloadMocks.getBookCoverage.mockReset().mockResolvedValue(null);
    onClose.mockReset();

    Object.defineProperty(navigator, "serviceWorker", {
      value: { controller: null },
      configurable: true,
    });
    Object.defineProperty(navigator, "storage", {
      value: { persisted: vi.fn(async () => false) },
      configurable: true,
    });
    removeShellCache();

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  async function render() {
    await act(async () => {
      root.render(<Preflight onClose={onClose} />);
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });
  }

  it("reports every check bad, and a 'not ready' verdict, with nothing set up", async () => {
    await render();
    const badChecks = container.querySelectorAll(".mobile-preflight-check.bad");
    expect(badChecks.length).toBe(3);
    expect(container.querySelector(".mobile-preflight-verdict")?.textContent).toMatch(/Not ready/);
  });

  it("reports every check good when SW-controlling, persisted, and shell-cached", async () => {
    Object.defineProperty(navigator, "serviceWorker", { value: { controller: {} }, configurable: true });
    Object.defineProperty(navigator, "storage", { value: { persisted: vi.fn(async () => true) }, configurable: true });
    installGoodShellCache(true);

    await render();
    const okChecks = container.querySelectorAll(".mobile-preflight-check.ok");
    expect(okChecks.length).toBe(3);
    expect(container.querySelector(".mobile-preflight-verdict")?.textContent).toMatch(/ready to load offline/);
  });

  it("shows 'no books downloaded yet' with an empty manifest", async () => {
    await render();
    expect(container.querySelector(".mobile-preflight-no-books")?.textContent).toMatch(/No books downloaded/);
  });

  it("lists real per-book coverage, resolving titles from the reader store", async () => {
    readerState.documents = [testDoc({ id: "doc-1", title: "Foundation" })];
    dbMocks.listManifests.mockResolvedValue([
      { docId: "doc-1", engineId: "kokoro", voiceId: "af_heart", speed: 1, chunkIdsDownloaded: [], totalChunks: 10, bytesDownloaded: 0, downloadState: "complete", chunksHash: "h", stale: false, verifiedAt: 1, updatedAt: 1 },
    ]);
    downloadMocks.getBookCoverage.mockResolvedValue(makeCoverage());

    await render();
    const bookRow = container.querySelector(".mobile-preflight-book")!;
    expect(bookRow.textContent).toContain("Foundation");
    expect(bookRow.textContent).toContain("100%");
  });

  it("falls back to the docId when the title isn't known, and flags a stale book", async () => {
    dbMocks.listManifests.mockResolvedValue([
      { docId: "doc-unknown", engineId: "kokoro", voiceId: "af_heart", speed: 1, chunkIdsDownloaded: [], totalChunks: 10, bytesDownloaded: 0, downloadState: "downloading", chunksHash: "h", stale: true, verifiedAt: 1, updatedAt: 1 },
    ]);
    downloadMocks.getBookCoverage.mockResolvedValue(makeCoverage({ stale: true, coverage: { totalChunks: 10, downloadedChunks: 4, fraction: 0.4, chapters: [] } }));

    await render();
    const bookRow = container.querySelector(".mobile-preflight-book")!;
    expect(bookRow.textContent).toContain("doc-unknown");
    expect(bookRow.textContent).toContain("stale");
  });

  it("re-runs every check on 'Recheck'", async () => {
    await render();
    expect(dbMocks.listManifests).toHaveBeenCalledTimes(1);
    const recheck = container.querySelector<HTMLButtonElement>(".mobile-preflight-recheck")!;
    await act(async () => {
      recheck.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(dbMocks.listManifests).toHaveBeenCalledTimes(2);
  });

  it("calls onClose from the close button and the overlay click, not from the panel click", async () => {
    await render();
    container.querySelector<HTMLButtonElement>(".mobile-icon-button")!.dispatchEvent(
      new MouseEvent("click", { bubbles: true }),
    );
    expect(onClose).toHaveBeenCalledTimes(1);

    container.querySelector<HTMLElement>(".mobile-preflight")!.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    expect(onClose).toHaveBeenCalledTimes(1); // still 1 -- stopPropagation on the panel

    container.querySelector<HTMLElement>(".mobile-preflight-overlay")!.dispatchEvent(
      new MouseEvent("click", { bubbles: true }),
    );
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
