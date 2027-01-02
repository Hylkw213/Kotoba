import { act, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { loadLaterParts } from "./lib/later";
import { loadStoredSidebarCollapsed, storeSidebarCollapsed } from "./lib/sidebarCollapsed";
import type { Document, GenerationState, Settings } from "./api/types";

/** `App.tsx` wires together a lot of real, store-backed components
 * (`Library`, `Upload`, `Reader`, `StatusBanner`, `SettingsDialog`) plus
 * live SSE subscriptions -- most of which this file doesn't care about
 * (each has its own test file), so those are replaced with light
 * stand-ins that just render an identifiable marker -- same "isolate the
 * thing this file actually tests" reasoning as mocking `usePlayerOptional`/
 * `useReaderStore` elsewhere in this repo, just at the component boundary
 * instead of the store boundary since `App` itself has no store logic of
 * its own to exercise.
 *
 * `Library` is mocked too, but its own props are CAPTURED (not just
 * stubbed) so this file can assert on the `filter` predicate `App.tsx`
 * passes it for each tab, without needing `Library.tsx`'s own rendering
 * logic (that's `Library.test.tsx`'s job). `LibraryTab` is left real
 * (only its own dependencies -- the store and `api.syncLibrary` -- are
 * mocked) since the empty-state behavior this file is asked to
 * cover IS that component's own logic.
 */

let mockDocuments: Document[] = [];
let mockLibraryLoaded = true;
let mockLibraryFailed = false;
let mockFindingBooks = false;
let mockSettings: Settings | null = { ...baseSettings(), library_folder_path: null };
let mockGeneration: GenerationState | null = null;
const providerMounts = vi.hoisted(() => ({ mount: vi.fn(), unmount: vi.fn() }));
let mockCurrentDocId: string | null = null;
const mockRecenter = vi.fn();
const mockLoadLibrary = vi.fn();
const mockRefreshGeneration = vi.fn();
const mockApplyGenerationState = vi.fn();
const mockLoadSettings = vi.fn();
const mockSyncLibrary = vi.fn();
const mockGetLibraryStatus = vi.fn();
// Handlers App passed to `subscribeToEvents`, by URL: the latest wins.
const mockSseHandlers = new Map<string, Record<string, (data: unknown) => void>>();
// Every open subscription, for an event more than one component listens to.
const mockSseSubscriptions = new Set<Record<string, (data: unknown) => void>>();
// Stable references (module-level, not re-created per selector call) --
// same contract a real zustand store has (action identities don't change
// across renders). Getting this wrong matters here specifically: App.tsx's
// own `useEffect(() => { loadLibrary(); loadEngines(); }, [loadLibrary,
// loadEngines])` would otherwise re-fire on every unrelated re-render
// (e.g. switching sidebar tabs) if `loadEngines` were a fresh `vi.fn()`
// each time, inflating `mockLoadLibrary`'s call count and making the
// loadLibrary assertions below flaky.
const mockOpenDocument = vi.fn();
const mockCloseDocument = vi.fn();
const mockOnExtractProgress = vi.fn();
const mockOnExtractDone = vi.fn();
const mockOnExtractFailed = vi.fn();
const mockLoadEngines = vi.fn();
const mockApplyEngineStatus = vi.fn();
// The mocked store isn't reactive: the setter mirrors the real one's
// persistence, flips the variable, and tests re-render <App /> to see it.
let mockSidebarCollapsed = false;
let mockFocusMode = false;
const mockSetSidebarCollapsed = vi.fn((on: boolean) => {
  storeSidebarCollapsed(on);
  mockSidebarCollapsed = on;
});

function baseSettings(): Settings {
  return {
    default_engine_id: "kokoro",
    default_voice_id: "af_heart",
    default_speed: 1.0,
    default_skip_captions: false,
    default_skip_footnotes: false,
    default_skip_tables: false,
    default_skip_front_matter: true,
    default_skip_references: true,
    vram_reserve_mb: 4096,
    library_folder_path: null,
    // The generated Settings type requires the fields the api always
    // returns (see the defaults in apps/api/app/models.py).
    add_opened_files: false,
    skip_credits: true,
    start_at_body: true,
    auto_rewind: true,
    skip_back_s: 15,
    skip_forward_s: 30,
    opus_bitrate_kbps: 24,
    downloads_paused: false,
    keep_earlier_voices: true,
    organize_library: false,
    collection_folders: false,
    library_files: false,
  };
}

vi.mock("./store/reader", () => ({
  eventsBack: vi.fn(),
  useReaderStore: (selector: (s: Record<string, unknown>) => unknown) =>
    selector({
      documents: mockDocuments,
      libraryLoaded: mockLibraryLoaded,
      libraryFailed: mockLibraryFailed,
      findingBooks: mockFindingBooks,
      settings: mockSettings,
      loadLibrary: mockLoadLibrary,
      loadSettings: mockLoadSettings,
      openDocument: mockOpenDocument,
      // Mirrors the real store: a no-op for the already-loaded book.
      ensureOpen: (id: string) => (mockCurrentDocId === id ? undefined : mockOpenDocument(id)),
      closeDocument: mockCloseDocument,
      onExtractProgress: mockOnExtractProgress,
      onExtractDone: mockOnExtractDone,
      onExtractFailed: mockOnExtractFailed,
      loadEngines: mockLoadEngines,
      applyEngineStatus: mockApplyEngineStatus,
      engines: [],
      currentDocId: mockCurrentDocId,
      currentDoc: null,
      generation: mockGeneration,
      refreshGeneration: mockRefreshGeneration,
      applyGenerationState: mockApplyGenerationState,
      focusMode: mockFocusMode,
      setFocusMode: vi.fn(),
      sidebarCollapsed: mockSidebarCollapsed,
      setSidebarCollapsed: mockSetSidebarCollapsed,
    }),
}));

vi.mock("./api/sse", () => ({
  subscribeToEvents: (url: string, handlers: Record<string, (data: unknown) => void>) => {
    mockSseHandlers.set(url, handlers);
    mockSseSubscriptions.add(handlers);
    return { close: () => mockSseSubscriptions.delete(handlers) };
  },
  docEventsUrl: (id: string) => `/api/docs/${id}/events`,
  globalEventsUrl: () => "/api/events",
}));

const mockSavedWords = vi.fn(async (): Promise<unknown[]> => []);
vi.mock("./api/learning", () => ({ listReferences: async () => [], listSavedWords: () => mockSavedWords() }));
vi.mock("./components/AddToLearningDialog", () => ({
  AddToLearningDialog: ({ files }: { files?: File[] }) => <div data-testid="add-learning">{files?.map((f) => f.name).join()}</div>,
}));
vi.mock("./components/WordsTab", () => ({ WordsTab: () => <div data-testid="words" /> }));

vi.mock("./api/client", () => ({
  getReadNext: async () => ({ document_ids: [] }),
  syncLibrary: (...args: unknown[]) => mockSyncLibrary(...args),
  getLibraryStatus: (...args: unknown[]) => mockGetLibraryStatus(...args),
  getLibraryTidy: async () => ({ enabled: true, confirmed: true, moves: [], pending: 0, pdf: 0, calibre: 0, uploads: 0, undoable: 0 }),
  getCollectionFolders: async () => ({ enabled: true, confirmed: true, moves: [], pending: 0, pdf: 0, calibre: 0, uploads: 0, undoable: 0 }),
}));

vi.mock("./components/NowPlayingBar", () => ({
  NowPlayingBar: () => null,
  useNowPlaying: () => null,
}));

vi.mock("./components/StatusBanner", () => ({
  StatusBanner: () => <div data-testid="status-banner" />,
}));
vi.mock("./components/Upload", () => ({
  Upload: () => <div data-testid="upload" />,
}));

let capturedLibraryProps: { filter?: (doc: Document) => boolean; emptyMessage?: string; heading?: string } | null = null;
vi.mock("./components/Library", () => ({
  Library: (props: { filter?: (doc: Document) => boolean; emptyMessage?: string; heading?: string }) => {
    capturedLibraryProps = props;
    return <div data-testid="library" />;
  },
}));
vi.mock("./components/QueueTab", () => ({
  QueueTab: ({ header }: { header?: (tools: React.ReactNode) => React.ReactNode }) => (
    <>
      {header?.(null)}
      <div data-testid="queue-tab" />
    </>
  ),
}));
vi.mock("./components/Reader", () => ({
  // The real top bar (title, Listen switch, focus/close) lives in Reader;
  // the stub keeps the two hooks the shell wires up: close and the nav toggle.
  Reader: (props: { onClose: () => void; navToggle?: React.ReactNode; listenMode: string }) => (
    <div data-testid="reader" data-listen-mode={props.listenMode}>
      {props.navToggle}
      <button className="reader-close-button" onClick={props.onClose} />
    </div>
  ),
}));
vi.mock("./components/PlayerBar", async () => {
  const { useShellActions } = await import("./shellActions");
  return {
    PlayerBar: (props: { showRecenter?: boolean; onOpenReader?: () => void }) => {
      const shell = useShellActions();
      return (
        <div data-testid="player-bar" data-show-recenter={String(props.showRecenter)}>
          <button data-testid="player-bar-open" onClick={props.onOpenReader} />
          <button data-testid="player-open-generation" onClick={() => shell?.openQueue()} />
        </div>
      );
    },
  };
});
vi.mock("./player/PlayerContext", () => ({
  PlayerProvider: ({ children }: { children: React.ReactNode }) => {
    useEffect(() => {
      providerMounts.mount();
      return () => providerMounts.unmount();
    }, []);
    return <>{children}</>;
  },
  usePlayer: () => ({ recenter: mockRecenter }),
}));
vi.mock("./components/StatsTab", () => ({
  StatsTab: () => <div data-testid="stats" />,
}));
vi.mock("./components/Trash", () => ({
  Trash: () => <div data-testid="trash" />,
}));
vi.mock("./components/SettingsDialog", () => ({
  SettingsDialog: ({ initialCategory }: { initialCategory?: string }) => (
    <div data-testid="settings-dialog" data-category={initialCategory} />
  ),
}));

function testDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-a",
    title: "outline",
    filename: "outline.pdf",
    format: "pdf",
    page_count: null,
    status: "ready",
    error: null,
    created_at: "2026-09-08T12:00:00Z",
    engine_id: null,
    voice_id: null,
    speed: 1,
    learning: false,
    text_damaged: false, text_growing: false,
    skip_captions: false,
    skip_footnotes: false,
    skip_tables: false,
    skip_front_matter: true,
    skip_references: true,
    position_sentence_id: null,
    position_offset_s: 0,
    total_words: null,
    library_book_id: null,
    has_cover: false,
    cover_version: null,
    reading_progress: null,
    last_active_at: null,
    background_synthesis: false,
    audio_mode: "save",
    finished: false,
    deleted_at: null,
    ephemeral: false,
    bookmark_count: 0,
    readable: true,
    collection_ids: [],
    ...overrides,
  };
}

beforeAll(loadLaterParts);

describe("App library page nav (All books / Uploads / Queue)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    window.location.hash = "";
    window.localStorage.clear();
    mockCurrentDocId = null;
    mockOpenDocument.mockReset();
    mockCloseDocument.mockReset();
    mockDocuments = [];
    mockSettings = baseSettings();
    mockGeneration = null;
    mockLoadLibrary.mockReset();
    mockLoadSettings.mockReset();
    mockSyncLibrary.mockReset();
    mockGetLibraryStatus.mockReset();
    mockGetLibraryStatus.mockResolvedValue({ reachable: true, detail: null });
    mockRefreshGeneration.mockReset();
    capturedLibraryProps = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.localStorage.clear();
  });

  const nav = () => container.querySelector<HTMLElement>('nav[aria-label="Main"]')!;
  const navItem = (label: string) =>
    Array.from(nav().querySelectorAll<HTMLButtonElement>("button")).find((b) => b.textContent === label)!;
  const click = (el: Element) => el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
  const pageTitle = () => container.querySelector(".ui-page-title")?.textContent;

  it("with no document open, the nav + library page fill the page: no sidebar, divider or <main>", async () => {
    await act(async () => {
      root.render(<App />);
    });
    expect(nav()).toBeTruthy();
    expect(nav().querySelector(".nav-brand")?.textContent).toBe("Kotoba");
    expect(container.querySelector(".library-view")).toBeTruthy();
    expect(container.querySelector("aside.sidebar")).toBeNull();
    expect(container.querySelector(".panel-divider")).toBeNull();
    expect(container.querySelector("main.main")).toBeNull();
  });

  it("opens on All books when no tab is stored", async () => {
    await act(async () => {
      root.render(<App />);
    });
    expect(navItem("All books").getAttribute("aria-current")).toBe("page");
    expect(pageTitle()).toBe("Library");
  });

  it("with a document open, the same nav sits beside <main> (no sidebar column, no divider)", async () => {
    window.location.hash = "#/doc/doc-1";
    await act(async () => {
      root.render(<App />);
    });
    expect(nav()).toBeTruthy();
    expect(nav().classList.contains("nav-hidden")).toBe(false);
    expect(nav().querySelector(".nav-brand")?.textContent).toBe("Kotoba");
    expect(container.querySelector("aside.sidebar")).toBeNull();
    expect(container.querySelector(".panel-divider")).toBeNull();
    expect(container.querySelector(".library-view")).toBeNull();
    expect(container.querySelector("main.main")).toBeTruthy();
    expect(container.querySelector('[data-testid="reader"]')).toBeTruthy();
  });

  it("lists the nav items in two sections and marks the stored Uploads page current", async () => {
    window.localStorage.setItem("panels.sidebarTab", "documents");
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector('[data-testid="upload"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="library"]')).toBeTruthy();
    expect(Array.from(nav().querySelectorAll(".nav-section")).map((e) => e.textContent)).toEqual([
      "Library",
      "Other",
    ]);
    // No phone bridge here, so no Phone item.
    expect(Array.from(nav().querySelectorAll("button")).map((b) => b.textContent)).toEqual([
      "Kotoba",
      "All books",
      "Uploads",
      "Queue",
      "Storage",
      "Settings",
      "Trash",
    ]);
    expect(navItem("Uploads").getAttribute("aria-current")).toBe("page");
    expect(navItem("All books").hasAttribute("aria-current")).toBe(false);
    expect(pageTitle()).toBe("Uploads");
    expect(container.querySelector('[data-testid="trash"]')).toBeNull();
    // Every nav icon is a drawn SVG, never a glyph.
    for (const b of Array.from(nav().querySelectorAll("button"))) {
      expect(b.querySelector("svg")).toBeTruthy();
    }
    expect(nav().textContent).not.toMatch(/[◉⚙☎🗑✕]/u);
  });

  it("opens Trash from the nav (current while open) and leaves via another nav item", async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      click(navItem("All books"));
    });
    await act(async () => {
      click(navItem("Trash"));
    });
    expect(container.querySelector('[data-testid="trash"]')).toBeTruthy();
    expect(pageTitle()).toBe("Trash");
    expect(navItem("Trash").getAttribute("aria-current")).toBe("page");
    expect(navItem("All books").hasAttribute("aria-current")).toBe(false);

    await act(async () => {
      click(navItem("All books"));
    });
    expect(container.querySelector('[data-testid="trash"]')).toBeNull();
    expect(navItem("All books").getAttribute("aria-current")).toBe("page");
  });

  it("has no Stats page in the nav (it lives in Settings)", async () => {
    await act(async () => {
      root.render(<App />);
    });
    expect(navItem("Stats")).toBeFalsy();
  });

  it("opens Settings from the nav", async () => {
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector('[data-testid="settings-dialog"]')).toBeNull();
    // Settings is an action, not a page: it never becomes the current item.
    await act(async () => {
      click(navItem("Settings"));
    });
    expect(container.querySelector('[data-testid="settings-dialog"]')).toBeTruthy();
    expect(navItem("Settings").hasAttribute("aria-current")).toBe(false);
  });

  it("shows the Phone item only when the desktop phone bridge exists", async () => {
    await act(async () => {
      root.render(<App />);
    });
    expect(nav().querySelector('[data-action="phone"]')).toBeNull();
    act(() => root.unmount());
    root = createRoot(container);
    (window as unknown as { kotobaDesktop: unknown }).kotobaDesktop = {
      phone: { status: async () => ({ devices: [], searching: false }), onStatus: () => () => undefined },
    };
    try {
      await act(async () => {
        root.render(<App />);
      });
      expect(nav().querySelector('[data-action="phone"]')).toBeTruthy();
    } finally {
      delete (window as unknown as { kotobaDesktop?: unknown }).kotobaDesktop;
    }
  });

  it("has no Generation nav item; the player's 'making' link opens Queue", async () => {
    mockCurrentDocId = "doc-x";
    await act(async () => {
      root.render(<App />);
    });
    expect(Array.from(nav().querySelectorAll("button")).some((b) => /generation/i.test(b.textContent ?? ""))).toBe(false);
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="player-open-generation"]')!.click();
    });
    expect(container.querySelector('[data-testid="queue-tab"]')).toBeTruthy();
    expect(pageTitle()).toBe("Queue");
    expect(navItem("Queue").getAttribute("aria-current")).toBe("page");
  });

  it("switches pages on a kotoba:goto-tab event and ignores unknown tabs", async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      window.dispatchEvent(new CustomEvent("kotoba:goto-tab", { detail: "queue" }));
    });
    expect(pageTitle()).toBe("Queue");
    await act(async () => {
      window.dispatchEvent(new CustomEvent("kotoba:goto-tab", { detail: "nonsense" }));
    });
    expect(pageTitle()).toBe("Queue");
  });

  it("shows a quiet count badge on Queue while the queue is non-empty", async () => {
    mockGeneration = { items: [{ doc_id: "a" }, { doc_id: "b" }, { doc_id: "c" }] } as unknown as GenerationState;
    await act(async () => {
      root.render(<App />);
    });
    const badge = nav().querySelector('[data-action="queue"] .ui-nav-item-badge')!;
    expect(badge.textContent).toBe("3");
    expect(badge.getAttribute("aria-hidden")).toBe("true");
    expect(nav().querySelector('[data-action="queue"]')!.getAttribute("aria-label")).toBe("Queue, 3 books");
  });

  it("does not persist the trash view across reloads", async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      click(navItem("Trash"));
    });
    expect(container.querySelector('[data-testid="trash"]')).toBeTruthy();
    expect(window.localStorage.getItem("panels.sidebarTab")).not.toBe("trash");
  });

  it('switching to "All books" hides Upload and the Uploads grid', async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      click(navItem("All books"));
    });

    expect(container.querySelector('[data-testid="upload"]')).toBeNull();
    expect(navItem("All books").getAttribute("aria-current")).toBe("page");
    expect(pageTitle()).toBe("Library");
    // The unconfigured empty state (LibraryTab is real here) -- see the
    // dedicated describe block below for its own assertions.
    expect(container.querySelector(".ui-empty-state-title")?.textContent).toBe(
      "No books yet",
    );
  });

  it('switching to "Queue" shows the Queue view and hides Upload', async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      click(navItem("Queue"));
    });
    expect(container.querySelector('[data-testid="queue-tab"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="upload"]')).toBeNull();
    expect(navItem("Queue").getAttribute("aria-current")).toBe("page");
    expect(pageTitle()).toBe("Queue");
    expect(window.localStorage.getItem("panels.sidebarTab")).toBe("queue");
  });

  it("keeps Uploads in the nav when its last book is deleted, also from another page", async () => {
    const inFolder = testDoc({ id: "a", library_book_id: "a.epub" });
    const upload = testDoc({ id: "b", library_book_id: null, status: "ready" });
    for (const docs of [[inFolder, upload], [inFolder], []]) {
      mockDocuments = docs;
      await act(async () => root.render(<App key={docs.length} />));
      expect(pageTitle()).toBe("Library");
      expect(navItem("Uploads")).toBeTruthy();
    }
    await act(async () => click(navItem("Uploads")));
    expect(pageTitle()).toBe("Uploads");
    expect(container.querySelector('[data-testid="upload"]')).toBeTruthy();
  });

  it('switching back to "Uploads" restores upload + the Library grid', async () => {
    mockDocuments = [testDoc({ id: "a", library_book_id: "a.epub" }), testDoc({ id: "b", library_book_id: null, status: "ready" })];
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      click(navItem("All books"));
    });
    await act(async () => {
      click(navItem("Uploads"));
    });

    expect(container.querySelector('[data-testid="upload"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="library"]')).toBeTruthy();
    expect(navItem("Uploads").getAttribute("aria-current")).toBe("page");
  });

  it("the name at the top goes to All books", async () => {
    window.localStorage.setItem("panels.sidebarTab", "queue");
    await act(async () => root.render(<App />));
    await act(async () => click(container.querySelector<HTMLElement>(".nav-brand button")!));
    expect(navItem("All books").getAttribute("aria-current")).toBe("page");
  });

  it("passes a filter to the Uploads Library grid that excludes library-imported documents", async () => {
    window.localStorage.setItem("panels.sidebarTab", "documents");
    await act(async () => {
      root.render(<App />);
    });

    expect(capturedLibraryProps?.filter?.(testDoc({ library_book_id: null }))).toBe(true);
    expect(capturedLibraryProps?.filter?.(testDoc({ library_book_id: "Fiction/Foundation.epub" }))).toBe(
      false,
    );
  });

  it("doesn't call Uploads empty while the books load, or when they couldn't be loaded", async () => {
    window.localStorage.setItem("panels.sidebarTab", "documents");
    const message = async () => {
      await act(async () => root.render(<App key={Math.random()} />));
      return (capturedLibraryProps as { emptyMessage?: string } | null)?.emptyMessage;
    };
    const loaded = mockLibraryLoaded;
    try {
      mockLibraryLoaded = false;
      expect(await message()).toBe("Loading…");
      mockLibraryLoaded = true;
      mockLibraryFailed = true;
      expect(await message()).toBe("Couldn't load your books.");
      mockLibraryFailed = false;
      expect(await message()).toContain("No uploads.");
    } finally {
      mockLibraryLoaded = loaded;
      mockLibraryFailed = false;
    }
  });

  it("the Uploads search field narrows the grid by title", async () => {
    window.localStorage.setItem("panels.sidebarTab", "documents");
    await act(async () => {
      root.render(<App />);
    });
    const input = container.querySelector<HTMLInputElement>('input[aria-label="Search uploads"]')!;
    expect(input.placeholder).toBe("Search");
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      setter.call(input, "out");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(capturedLibraryProps?.filter?.(testDoc({ title: "outline" }))).toBe(true);
    expect(capturedLibraryProps?.filter?.(testDoc({ title: "other" }))).toBe(false);
    expect(capturedLibraryProps?.emptyMessage).toBe("No books match your search.");
  });

  it("persists the selected page to localStorage and restores it on remount", async () => {
    expect(window.localStorage.getItem("panels.sidebarTab")).toBeNull();

    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      click(navItem("All books"));
    });
    expect(window.localStorage.getItem("panels.sidebarTab")).toBe("library");

    // Fresh mount (simulates a reload) -- should come back on "All books".
    act(() => root.unmount());
    container.remove();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root.render(<App />);
    });

    expect(navItem("All books").getAttribute("aria-current")).toBe("page");
  });
});

describe("App reader-mode sidebar (compact nav, no emoji glyphs)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    window.location.hash = "#/doc/doc-1";
    window.localStorage.clear();
    mockSidebarCollapsed = false;
    mockDocuments = [];
    mockSettings = baseSettings();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.localStorage.clear();
  });

  const nav = () => container.querySelector<HTMLElement>('nav[aria-label="Main"]')!;
  const navItem = (label: string) =>
    Array.from(nav().querySelectorAll<HTMLButtonElement>(".nav-item")).find((b) => b.textContent === label)!;

  it("shows the library nav (both sections, SVG icons) with no page marked current while reading", async () => {
    window.localStorage.setItem("panels.sidebarTab", "documents");
    await act(async () => {
      root.render(<App />);
    });
    const items = Array.from(nav().querySelectorAll<HTMLButtonElement>(".nav-item"));
    expect(items.map((b) => b.textContent)).toEqual(["All books", "Uploads", "Queue", "Storage", "Settings", "Trash"]);
    expect(items.every((b) => b.querySelector("svg"))).toBe(true);
    expect(items.some((b) => b.hasAttribute("aria-current"))).toBe(false);
  });

  it("choosing a library page leaves the reader and shows that page", async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      navItem("Trash").click();
    });
    expect(window.location.hash).toBe("");
    expect(container.querySelector('[data-testid="trash"]')).toBeTruthy();
    expect(navItem("Trash").getAttribute("aria-current")).toBe("page");
    expect(container.querySelector('[data-testid="reader"]')).toBeNull();
  });

  it("Settings opens its dialog from the nav without leaving the reader", async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      navItem("Settings").click();
    });
    expect(container.querySelector('[data-testid="settings-dialog"]')).toBeTruthy();
    expect(window.location.hash).toBe("#/doc/doc-1");
  });
});

describe("App Library page (LibraryTab -- real component, store/api mocked)", () => {
  let root: Root;
  let container: HTMLDivElement;

  function switchToLibraryTab(): void {
    const item = Array.from(
      container.querySelectorAll<HTMLButtonElement>('nav[aria-label="Main"] button'),
    ).find((t) => t.textContent === "All books")!;
    item.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
  }

  beforeEach(() => {
    window.location.hash = "";
    window.localStorage.clear();
    mockDocuments = [];
    mockSettings = baseSettings();
    mockLoadLibrary.mockReset();
    mockLoadSettings.mockReset();
    mockSyncLibrary.mockReset();
    mockGetLibraryStatus.mockReset();
    mockGetLibraryStatus.mockResolvedValue({ reachable: true, detail: null });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.localStorage.clear();
  });

  it("shows the unconfigured empty state with ways to add a book when no library_folder_path is set", async () => {
    mockSettings = { ...baseSettings(), library_folder_path: null };
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });

    expect(container.querySelector(".ui-empty-state-title")?.textContent).toBe(
      "No books yet",
    );
    expect(container.querySelector('.ui-empty-state input[type="file"]')).toBeTruthy();
    const openSettingsButton = container.querySelector<HTMLButtonElement>(".library-tab-open-settings");
    expect(openSettingsButton).toBeTruthy();

    await act(async () => {
      openSettingsButton?.click();
    });
    expect(container.querySelector<HTMLElement>('[data-testid="settings-dialog"]')?.dataset.category).toBe("library");
  });

  it("puts the Library title and search field in the page header, and an 'All books' heading on the grid", async () => {
    mockDocuments = [testDoc({ id: "a" })];
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });
    const header = container.querySelector(".ui-page-header")!;
    expect(header.querySelector(".ui-page-title")?.textContent).toBe("Library");
    expect(header.querySelector('input[aria-label="Search library"]')?.getAttribute("placeholder")).toBe("Search");
    expect(capturedLibraryProps && (capturedLibraryProps as { heading?: string }).heading).toBe("All books");
  });

  it("has no Rescan button in the library toolbar (it is in Settings)", async () => {
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });
    const header = container.querySelector(".ui-page-header")!;
    expect(Array.from(header.querySelectorAll("button")).some((b) => /rescan/i.test(b.textContent ?? ""))).toBe(false);
  });

  it("says when the library folder isn't answering, and stops saying it when it does again", async () => {
    mockSettings = { ...baseSettings(), library_folder_path: "/mnt/nas/Books" };
    const detail = "The library folder /mnt/nas/Books isn't answering (network share?)";
    mockGetLibraryStatus.mockResolvedValue({ reachable: false, detail });

    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });

    expect(container.querySelector(".library-tab-sync-error")?.textContent).toBe(
      `${detail}. Kotoba syncs it again as soon as it answers.`,
    );

    mockLoadLibrary.mockClear();
    await act(async () => {
      for (const handlers of mockSseSubscriptions) handlers["library.status"]?.({ reachable: true, detail: null });
    });
    expect(container.querySelector(".library-tab-sync-error")).toBeNull();
    expect(mockLoadLibrary).toHaveBeenCalled();
  });

  it("an empty library folder: says where to put books, and looks again on request", async () => {
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };
    await act(async () => root.render(<App />));
    await act(async () => switchToLibraryTab());
    const page = () => container.textContent!;
    expect(page()).toContain("No books yet");
    expect(page()).toContain("Put books in /home/me/Books");
    expect(page()).not.toContain("Choose a library folder");
    mockLoadLibrary.mockClear();
    const again = [...container.querySelectorAll("button")].find((b) => b.textContent === "Look again")!;
    await act(async () => again.click());
    expect(mockLoadLibrary).toHaveBeenCalled();
  });

  it("doesn't say there are no books before it knows", async () => {
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };
    mockLibraryLoaded = false;
    await act(async () => root.render(<App />));
    await act(async () => switchToLibraryTab());
    expect(container.textContent).toContain("Loading…");
    expect(container.textContent).not.toContain("No books");
    mockLibraryLoaded = true;
    mockFindingBooks = true; // a folder was just chosen
    await act(async () => root.render(<App key="again" />));
    await act(async () => switchToLibraryTab());
    expect(container.textContent).toContain("Looking for your books…");
    expect(container.textContent).not.toContain("No books");
    mockFindingBooks = false;
  });

  const navLabels = () => [...document.querySelectorAll(".nav-item")].map((b) => b.textContent);
  const navSections = () => [...document.querySelectorAll(".nav-section")].map((s) => s.textContent);
  const drop = () => {
    const e = new Event("drop", { bubbles: true, cancelable: true });
    Object.assign(e, { dataTransfer: { types: ["Files"], files: [new File(["a"], "a.epub")] } });
    document.body.dispatchEvent(e);
  };

  const click = (text: string) =>
    act(async () => [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === text)!.click());

  it("has Languages once a book is learned with, with its books and its words", async () => {
    mockDocuments = [testDoc({ id: "es", learning: true }), testDoc({ id: "en" })];
    await act(async () => root.render(<App />));
    await act(async () => switchToLibraryTab());
    expect(capturedLibraryProps?.filter?.(mockDocuments[0])).toBe(true);
    expect(navSections()).toEqual(["Library", "Languages", "Other"]);
    await click("Books");
    expect(document.querySelector("h1")!.textContent).toBe("Language books");
    expect(capturedLibraryProps?.filter?.(mockDocuments[0])).toBe(true);
    expect(capturedLibraryProps?.filter?.(mockDocuments[1])).toBe(false);
    await click("Words");
    expect(document.querySelector('[data-testid="words"]')).not.toBeNull();
    // A book dropped here, on the words too, is a book to learn with.
    await act(async () => drop());
    expect(document.querySelector('[data-testid="add-learning"]')?.textContent).toBe("a.epub");
    expect(document.querySelector('[data-testid="words"]')).toBeNull();
  });

  it("has no Languages without a book for it, and says so when the last one goes", async () => {
    mockDocuments = [testDoc({ id: "en" })];
    await act(async () => root.render(<App />));
    expect(navSections()).not.toContain("Languages");
    expect(navLabels()).not.toContain("Words");
    act(() => root.unmount());
    root = createRoot(container);
    window.localStorage.setItem("panels.sidebarTab", "learning");
    await act(async () => root.render(<App />));
    expect(container.textContent).toContain("No books to learn with yet");
  });

  it("keeps it while there are only saved words, and opens on them", async () => {
    window.localStorage.setItem("panels.sidebarTab", "words");
    mockSavedWords.mockResolvedValueOnce([{}]);
    await act(async () => root.render(<App />));
    expect(navSections()).toContain("Languages");
    expect(document.querySelector('[data-testid="words"]')).not.toBeNull();
  });
});

describe("App reader shell has no resizable sidebar", () => {
  it("renders no panel divider in the shell (the chapter divider belongs to Reader)", async () => {
    window.location.hash = "#/doc/doc-1";
    window.localStorage.clear();
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector(".app > .panel-divider")).toBeNull();
    expect(container.querySelector(".app > .nav")).toBeTruthy();
    act(() => root.unmount());
    container.remove();
    window.location.hash = "";
  });
});

describe("App sidebar collapse (independent of focus mode)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    window.location.hash = "#/doc/doc-1";
    window.localStorage.clear();
    mockSidebarCollapsed = false;
    mockDocuments = [];
    mockSettings = baseSettings();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.localStorage.clear();
    mockSidebarCollapsed = false;
  });

  // Click, then re-render so the (non-reactive) mocked store is re-read.
  const click = (el: Element | null) =>
    act(() => {
      (el as HTMLElement).click();
      root.render(<App />);
    });

  it("hides the nav, shows an expand button, and restores it", async () => {
    await act(async () => {
      root.render(<App />);
    });
    const hide = container.querySelector('button[aria-label="Hide sidebar"]');
    expect(hide?.getAttribute("aria-expanded")).toBe("true");
    expect(hide?.getAttribute("title")).toBe("Hide sidebar (Shift+B)"); // plain B bookmarks
    click(hide);

    const nav = container.querySelector("nav.nav")!;
    expect(nav.classList.contains("nav-hidden")).toBe(true);
    expect(nav.hasAttribute("inert")).toBe(true);
    expect(nav.getAttribute("aria-hidden")).toBe("true");
    expect(container.querySelector(".app.app-sidebar-collapsed")).toBeTruthy();
    expect(container.querySelector(".main")).toBeTruthy();
    const show = container.querySelector('button[aria-label="Show sidebar"]');
    expect(show?.getAttribute("aria-expanded")).toBe("false");
    expect(window.localStorage.getItem("panels.sidebarCollapsed")).toBe("1");

    click(show);
    expect(container.querySelector("nav.nav")!.classList.contains("nav-hidden")).toBe(false);
    expect(container.querySelector("nav.nav")!.hasAttribute("inert")).toBe(false);
    expect(container.querySelector(".app-sidebar-collapsed")).toBeNull();
    expect(container.querySelector('button[aria-label="Show sidebar"]')).toBeNull();
    expect(window.localStorage.getItem("panels.sidebarCollapsed")).toBe("0");
  });

  it("restores the collapsed state from localStorage on a fresh load", async () => {
    window.localStorage.setItem("panels.sidebarCollapsed", "1");
    mockSidebarCollapsed = loadStoredSidebarCollapsed();
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector("nav.nav")!.hasAttribute("inert")).toBe(true);
    expect(container.querySelector('button[aria-label="Show sidebar"]')).toBeTruthy();
  });

  it("renders the hamburger when collapsed and clicking it expands the nav", async () => {
    mockSidebarCollapsed = true;
    await act(async () => {
      root.render(<App />);
    });
    const burger = container.querySelector(".sidebar-hamburger");
    expect(burger?.getAttribute("aria-label")).toBe("Show sidebar");
    expect(burger?.getAttribute("title")).toBe("Show sidebar (Shift+B)");
    expect(burger?.querySelector("svg")).toBeTruthy();
    click(burger);
    expect(mockSetSidebarCollapsed).toHaveBeenLastCalledWith(false);
    expect(container.querySelector("nav.nav")!.classList.contains("nav-hidden")).toBe(false);
    expect(container.querySelector(".sidebar-hamburger")).toBeNull();
  });

  it("focus mode hides the nav too, with no hamburger", async () => {
    mockFocusMode = true;
    try {
      await act(async () => {
        root.render(<App />);
      });
      expect(container.querySelector("nav.nav")!.classList.contains("nav-hidden")).toBe(true);
      expect(container.querySelector(".app")!.classList.contains("app-focus")).toBe(true);
      expect(container.querySelector(".sidebar-hamburger")).toBeNull();
    } finally {
      mockFocusMode = false;
    }
  });

  it("always shows the nav (without the hide/show sidebar buttons) when no document is open", async () => {
    window.location.hash = "";
    mockSidebarCollapsed = true;
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector('nav[aria-label="Main"]')).toBeTruthy();
    expect(container.querySelector('button[aria-label="Hide sidebar"]')).toBeNull();
    expect(container.querySelector('button[aria-label="Show sidebar"]')).toBeNull();
  });
});

describe("App player bar / loaded-vs-visible book", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    providerMounts.mount.mockReset();
    providerMounts.unmount.mockReset();
    window.location.hash = "";
    window.localStorage.clear();
    mockCurrentDocId = null;
    mockOpenDocument.mockReset();
    mockCloseDocument.mockReset();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.location.hash = "";
  });

  it("shows the player bar in the library view when a book is loaded", async () => {
    mockCurrentDocId = "doc-1";
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector('[data-testid="player-bar"]')).not.toBeNull();
  });

  it("hides the player bar when nothing is loaded", async () => {
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector('[data-testid="player-bar"]')).toBeNull();
  });

  it("docks the same full-width player bar in the reader, with recenter and no open-reader hook", async () => {
    mockCurrentDocId = "doc-1";
    window.location.hash = "#/doc/doc-1";
    await act(async () => {
      root.render(<App />);
    });
    const bar = container.querySelector('[data-testid="player-bar"]')!;
    expect(bar).not.toBeNull();
    expect(bar.closest(".library-player-dock")).not.toBeNull();
    expect(container.querySelector(".app")!.classList.contains("has-library-player")).toBe(true);
    expect(bar.getAttribute("data-show-recenter")).toBe("true");
  });

  it("leaving the reader does not close the document", async () => {
    mockCurrentDocId = "doc-1";
    window.location.hash = "#/doc/doc-1";
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      container.querySelector<HTMLButtonElement>(".reader-close-button")!.click();
    });
    expect(mockCloseDocument).not.toHaveBeenCalled();
    expect(container.querySelector('[data-testid="player-bar"]')).not.toBeNull();
    // The player provider sits above both views: never torn down by the switch.
    expect(providerMounts.mount).toHaveBeenCalledTimes(1);
    expect(providerMounts.unmount).not.toHaveBeenCalled();
  });

  it("re-opening the loaded book does not reload it; a different book replaces it", async () => {
    mockCurrentDocId = "doc-1";
    window.location.hash = "#/doc/doc-1";
    await act(async () => {
      root.render(<App />);
    });
    expect(mockOpenDocument).not.toHaveBeenCalled();
    await act(async () => {
      window.location.hash = "#/doc/doc-2";
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });
    expect(mockOpenDocument).toHaveBeenCalledWith("doc-2");
  });

  it("library player bar hides recenter; clicking the title area recenters and restores the reader hash", async () => {
    mockCurrentDocId = "doc-1";
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector('[data-testid="player-bar"]')!.getAttribute("data-show-recenter")).toBe("false");
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="player-bar-open"]')!.click();
    });
    expect(mockRecenter).toHaveBeenCalledTimes(1);
    expect(window.location.hash).toBe("#/doc/doc-1");
  });
});

describe("App settings.changed (#205)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    window.location.hash = "";
    mockCurrentDocId = null;
    mockSettings = baseSettings();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  async function receive(reason: string): Promise<void> {
    await act(async () => {
      root.render(<App />);
    });
    mockLoadSettings.mockReset();
    mockLoadLibrary.mockReset();
    await act(async () => {
      for (const handlers of mockSseSubscriptions) handlers["settings.changed"]?.({ reason });
    });
  }

  it("reloads the settings when they were written elsewhere", async () => {
    await receive("settings");
    expect(mockLoadSettings).toHaveBeenCalledTimes(1);
    expect(mockLoadLibrary).not.toHaveBeenCalled();
  });

  it("also reloads the documents when their start moved", async () => {
    await receive("start_at_body");
    expect(mockLoadSettings).toHaveBeenCalledTimes(1);
    expect(mockLoadLibrary).toHaveBeenCalledTimes(1);
  });
});
