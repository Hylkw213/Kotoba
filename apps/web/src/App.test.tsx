import { act, useEffect } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { SIDEBAR_WIDTH_KEY } from "./lib/panelResize";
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
 * mocked) since the "Rescan"/empty-state behavior this file is asked to
 * cover IS that component's own logic.
 */

let mockDocuments: Document[] = [];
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
// Stable references (module-level, not re-created per selector call) --
// same contract a real zustand store has (action identities don't change
// across renders). Getting this wrong matters here specifically: App.tsx's
// own `useEffect(() => { loadLibrary(); loadEngines(); }, [loadLibrary,
// loadEngines])` would otherwise re-fire on every unrelated re-render
// (e.g. switching sidebar tabs) if `loadEngines` were a fresh `vi.fn()`
// each time, inflating `mockLoadLibrary`'s call count and making the
// Rescan-button assertions below flaky.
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
    gpu_mode: "full",
    vram_reserve_mb: 4096,
    library_folder_path: null,
  };
}

vi.mock("./store/reader", () => ({
  useReaderStore: (selector: (s: Record<string, unknown>) => unknown) =>
    selector({
      documents: mockDocuments,
      settings: mockSettings,
      loadLibrary: mockLoadLibrary,
      loadSettings: mockLoadSettings,
      openDocument: mockOpenDocument,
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
      sidebarCollapsed: mockSidebarCollapsed,
      setSidebarCollapsed: mockSetSidebarCollapsed,
    }),
}));

vi.mock("./api/sse", () => ({
  subscribeToEvents: () => ({ close: () => {} }),
  docEventsUrl: (id: string) => `/api/docs/${id}/events`,
  globalEventsUrl: () => "/api/events",
}));

vi.mock("./api/client", () => ({
  syncLibrary: (...args: unknown[]) => mockSyncLibrary(...args),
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
vi.mock("./components/DownloadsTab", () => ({
  DownloadsTab: () => <div data-testid="downloads-tab" />,
}));
vi.mock("./components/Reader", () => ({
  Reader: () => <div data-testid="reader" />,
}));
vi.mock("./components/PlayerBar", async () => {
  const { useShellActions } = await import("./shellActions");
  return {
    PlayerBar: (props: { showRecenter?: boolean; onOpenReader?: () => void }) => {
      const shell = useShellActions();
      return (
        <div data-testid="player-bar" data-show-recenter={String(props.showRecenter)}>
          <button data-testid="player-bar-open" onClick={props.onOpenReader} />
          <button data-testid="player-open-generation" onClick={() => shell?.openGeneration()} />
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
vi.mock("./components/Trash", () => ({
  Trash: () => <div data-testid="trash" />,
}));
vi.mock("./components/GenerationPanel", () => ({
  GenerationPanel: () => <div data-testid="generation-panel" />,
}));
vi.mock("./components/SettingsDialog", () => ({
  SettingsDialog: () => <div data-testid="settings-dialog" />,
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
    last_active_at: null,
    background_synthesis: false,
    finished: false,
    deleted_at: null,
    ...overrides,
  };
}

describe("App library page nav (All books / Uploads / Downloads)", () => {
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
  const pageTitle = () => container.querySelector(".page-title")?.textContent;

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

  it("with a document open, the sidebar is a fixed-width panel beside <main>", async () => {
    window.location.hash = "#/doc/doc-1";
    await act(async () => {
      root.render(<App />);
    });
    const sidebar = container.querySelector<HTMLElement>(".sidebar")!;
    expect(sidebar.style.flex).toMatch(/^0 1 \d+px$/);
    expect(container.querySelector('nav[aria-label="Main"]')).toBeNull();
    expect(container.querySelector(".panel-divider")).toBeTruthy();
    expect(container.querySelector("main.main")).toBeTruthy();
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
      "All books",
      "Uploads",
      "Downloads",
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

  it("has no Generation nav item, but the player can open it through ShellActions", async () => {
    mockCurrentDocId = "doc-x";
    await act(async () => {
      root.render(<App />);
    });
    expect(Array.from(nav().querySelectorAll("button")).some((b) => /generation/i.test(b.textContent ?? ""))).toBe(false);
    await act(async () => {
      container.querySelector<HTMLButtonElement>('[data-testid="player-open-generation"]')!.click();
    });
    expect(container.querySelector('[data-testid="generation-panel"]')).toBeTruthy();
    expect(pageTitle()).toBe("Generation");
    // None of the nav items is current while Generation is shown, and it is not remembered.
    expect(nav().querySelector('[aria-current="page"]')).toBeNull();
    expect(window.localStorage.getItem("panels.sidebarTab")).not.toBe("generation");

    await act(async () => {
      click(navItem("Downloads"));
    });
    expect(container.querySelector('[data-testid="generation-panel"]')).toBeNull();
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
    expect(container.querySelector(".library-tab-message")?.textContent).toBe(
      "No library folder configured",
    );
  });

  it('switching to "Downloads" shows the Downloads view and hides Upload', async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      click(navItem("Downloads"));
    });
    expect(container.querySelector('[data-testid="downloads-tab"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="upload"]')).toBeNull();
    expect(navItem("Downloads").getAttribute("aria-current")).toBe("page");
    expect(pageTitle()).toBe("Downloads");
    expect(window.localStorage.getItem("panels.sidebarTab")).toBe("downloads");
  });

  it('switching back to "Uploads" restores upload + the Library grid', async () => {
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

  it("lists All books / Uploads / Downloads as a compact nav and offers Settings and Trash as icon buttons", async () => {
    window.localStorage.setItem("panels.sidebarTab", "documents");
    await act(async () => {
      root.render(<App />);
    });
    const items = Array.from(container.querySelectorAll<HTMLButtonElement>('nav[aria-label="Library"] button'));
    expect(items.map((b) => b.textContent)).toEqual(["All books", "Uploads", "Downloads"]);
    expect(items[1].getAttribute("aria-current")).toBe("page");
    expect(container.querySelector('.sidebar-header [aria-label="Settings"] svg')).toBeTruthy();
    expect(container.querySelector('.sidebar-header [aria-label="Trash"] svg')).toBeTruthy();
    // The reader's focus/close buttons are SVG icons, not glyphs.
    expect(container.querySelector(".reader-focus-button svg")).toBeTruthy();
    expect(container.querySelector(".reader-close-button svg")).toBeTruthy();
    expect(container.querySelector(".reader-close-button")?.textContent).toBe("");
  });

  it("opens Trash and Settings from the header icons", async () => {
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      container.querySelector<HTMLButtonElement>('.sidebar-header [aria-label="Trash"]')!.click();
    });
    expect(container.querySelector('[data-testid="trash"]')).toBeTruthy();
    expect(container.querySelector(".sidebar-subheader")?.textContent).toBe("Trash");
    await act(async () => {
      container.querySelector<HTMLButtonElement>('.sidebar-header [aria-label="Settings"]')!.click();
    });
    expect(container.querySelector('[data-testid="settings-dialog"]')).toBeTruthy();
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
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.localStorage.clear();
  });

  it("shows the unconfigured empty state with an Open Settings button when no library_folder_path is set", async () => {
    mockSettings = { ...baseSettings(), library_folder_path: null };
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });

    expect(container.querySelector(".library-tab-message")?.textContent).toBe(
      "No library folder configured",
    );
    const openSettingsButton = container.querySelector<HTMLButtonElement>(".library-tab-open-settings");
    expect(openSettingsButton).toBeTruthy();

    await act(async () => {
      openSettingsButton?.click();
    });
    expect(container.querySelector('[data-testid="settings-dialog"]')).toBeTruthy();
  });

  it("puts the Library title, rescan and search field in the page header, and an 'All books' heading on the grid", async () => {
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };
    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });
    const header = container.querySelector(".page-header")!;
    expect(header.querySelector(".page-title")?.textContent).toBe("Library");
    expect(header.querySelector('input[aria-label="Search library"]')?.getAttribute("placeholder")).toBe("Search");
    expect(header.querySelector(".library-tab-rescan")).toBeTruthy();
    expect(capturedLibraryProps && (capturedLibraryProps as { heading?: string }).heading).toBe("All books");
  });

  it('clicking "Rescan folder" calls syncLibrary then loadLibrary', async () => {
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };
    const callOrder: string[] = [];
    mockSyncLibrary.mockImplementation(async () => {
      callOrder.push("sync");
      return { imported: 3, skipped: 1, total: 4, errors: 0 };
    });
    mockLoadLibrary.mockImplementation(async () => {
      callOrder.push("load");
    });

    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });

    // `App.tsx`'s own mount effect (`loadLibrary()`/`loadEngines()`) also
    // calls the same `loadLibrary` mock -- clear here so the assertions
    // below are scoped to just the Rescan click.
    mockSyncLibrary.mockClear();
    mockLoadLibrary.mockClear();
    callOrder.length = 0;

    const rescanButton = container.querySelector<HTMLButtonElement>(".library-tab-rescan")!;
    await act(async () => {
      rescanButton.click();
    });

    expect(mockSyncLibrary).toHaveBeenCalledTimes(1);
    expect(mockLoadLibrary).toHaveBeenCalledTimes(1);
    expect(callOrder).toEqual(["sync", "load"]);
    expect(container.querySelector(".library-tab-sync-message")?.textContent).toBe("Imported 3 new books");
  });

  it('shows an inline error when Rescan fails, without calling loadLibrary', async () => {
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };
    mockSyncLibrary.mockRejectedValue(new Error("disk error"));

    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });
    mockLoadLibrary.mockClear(); // scope the assertion below to the Rescan click, not App's mount effect

    const rescanButton = container.querySelector<HTMLButtonElement>(".library-tab-rescan")!;
    await act(async () => {
      rescanButton.click();
    });

    expect(container.querySelector(".library-tab-sync-error")?.textContent).toBe("disk error");
    expect(mockLoadLibrary).not.toHaveBeenCalled();
  });

  it("passes the no-books-found emptyMessage down to Library when configured but no search text", async () => {
    // `Library` itself is mocked in this file (its own empty-state
    // rendering is `Library.test.tsx`'s job) -- assert on the
    // `emptyMessage` prop LibraryTab computed and passed down instead of
    // on rendered DOM text.
    mockSettings = { ...baseSettings(), library_folder_path: "/home/me/Books" };

    await act(async () => {
      root.render(<App />);
    });
    await act(async () => {
      switchToLibraryTab();
    });

    expect(capturedLibraryProps?.emptyMessage).toBe(
      "No books found in /home/me/Books — add PDF/EPUB files there and Rescan.",
    );
    expect(capturedLibraryProps?.filter?.(testDoc({ library_book_id: "x.epub" }))).toBe(true);
    expect(capturedLibraryProps?.filter?.(testDoc({ library_book_id: null }))).toBe(false);
  });
});

describe("App sidebar divider (drag to resize)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    // The divider (and <main>) only render with a document open -- with
    // no doc the sidebar takes the whole page (see App.tsx `fullPage`).
    window.location.hash = "#/doc/doc-1";
    window.localStorage.clear();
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
    document.body.classList.remove("is-resizing");
  });

  it("renders a separator between the sidebar and main", async () => {
    await act(async () => {
      root.render(<App />);
    });
    const divider = container.querySelector(".app > .panel-divider");
    expect(divider).toBeTruthy();
    expect(divider?.getAttribute("role")).toBe("separator");
  });

  it("a drag resizes the sidebar live and persists the width to localStorage", async () => {
    await act(async () => {
      root.render(<App />);
    });
    const app = container.querySelector(".app")!;
    const sidebar = container.querySelector<HTMLDivElement>(".sidebar")!;
    const divider = container.querySelector(".panel-divider")!;

    // jsdom computes no layout — fake the on-screen geometry the divider
    // measures (panel's rendered width, container's width).
    let w = 280;
    sidebar.getBoundingClientRect = () =>
      ({ width: w, height: 0, top: 0, left: 0, right: w, bottom: 0, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    Object.defineProperty(app, "clientWidth", { value: 1200, configurable: true });
    const pointerAt = (el: Element, type: string, x: number) =>
      act(() => {
        el.dispatchEvent(
          new PointerEvent(type, { bubbles: true, cancelable: true, clientX: x, pointerId: 1 }),
        );
      });

    pointerAt(divider, "pointerdown", 100);
    expect(window.localStorage.getItem(SIDEBAR_WIDTH_KEY)).toBeNull(); // not persisted mid-drag
    pointerAt(divider, "pointermove", 150); // +50 → 330
    expect(sidebar.style.flex).toBe("0 1 330px");
    pointerAt(divider, "pointerup", 150);
    expect(window.localStorage.getItem(SIDEBAR_WIDTH_KEY)).toBe("330");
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

  it("hides the sidebar and divider, shows an expand button, and restores them", async () => {
    await act(async () => {
      root.render(<App />);
    });
    const hide = container.querySelector('button[aria-label="Hide sidebar"]');
    expect(hide?.getAttribute("aria-expanded")).toBe("true");
    click(hide);

    const aside = container.querySelector("aside.sidebar")!;
    expect(aside.classList.contains("sidebar-hidden")).toBe(true);
    expect(aside.hasAttribute("inert")).toBe(true);
    expect(aside.getAttribute("aria-hidden")).toBe("true");
    expect(container.querySelector(".app.app-sidebar-collapsed")).toBeTruthy();
    expect(container.querySelector(".panel-divider")).toBeNull();
    expect(container.querySelector(".main")).toBeTruthy();
    const show = container.querySelector('button[aria-label="Show sidebar"]');
    expect(show?.getAttribute("aria-expanded")).toBe("false");
    expect(window.localStorage.getItem("panels.sidebarCollapsed")).toBe("1");

    click(show);
    expect(container.querySelector("aside.sidebar")!.classList.contains("sidebar-hidden")).toBe(false);
    expect(container.querySelector("aside.sidebar")!.hasAttribute("inert")).toBe(false);
    expect(container.querySelector(".app-sidebar-collapsed")).toBeNull();
    expect(container.querySelector(".panel-divider")).toBeTruthy();
    expect(container.querySelector('button[aria-label="Show sidebar"]')).toBeNull();
    expect(window.localStorage.getItem("panels.sidebarCollapsed")).toBe("0");
  });

  it("restores the collapsed state from localStorage on a fresh load", async () => {
    window.localStorage.setItem("panels.sidebarCollapsed", "1");
    mockSidebarCollapsed = loadStoredSidebarCollapsed();
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector("aside.sidebar")!.hasAttribute("inert")).toBe(true);
    expect(container.querySelector('button[aria-label="Show sidebar"]')).toBeTruthy();
  });

  it("renders the hamburger when collapsed and clicking it expands the sidebar", async () => {
    mockSidebarCollapsed = true;
    await act(async () => {
      root.render(<App />);
    });
    const burger = container.querySelector(".sidebar-hamburger");
    expect(burger?.getAttribute("aria-label")).toBe("Show sidebar");
    expect(burger?.getAttribute("title")).toBe("Show sidebar (b)");
    click(burger);
    expect(mockSetSidebarCollapsed).toHaveBeenLastCalledWith(false);
    expect(container.querySelector("aside.sidebar")!.classList.contains("sidebar-hidden")).toBe(false);
    expect(container.querySelector(".sidebar-hamburger")).toBeNull();
  });

  it("dragging the divider below the threshold collapses and keeps the stored width", async () => {
    window.localStorage.setItem(SIDEBAR_WIDTH_KEY, "300");
    await act(async () => {
      root.render(<App />);
    });
    const app = container.querySelector(".app")!;
    const sidebar = container.querySelector<HTMLDivElement>(".sidebar")!;
    const divider = container.querySelector(".panel-divider")!;
    sidebar.getBoundingClientRect = () =>
      ({ width: 300, height: 0, top: 0, left: 0, right: 300, bottom: 0, x: 0, y: 0, toJSON: () => ({}) }) as DOMRect;
    Object.defineProperty(app, "clientWidth", { value: 1200, configurable: true });
    const pointerAt = (el: Element, type: string, x: number) =>
      act(() => {
        el.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, clientX: x, pointerId: 1 }));
      });
    pointerAt(divider, "pointerdown", 300);
    pointerAt(divider, "pointermove", 100); // raw 100 < 140
    pointerAt(divider, "pointerup", 100);
    expect(mockSetSidebarCollapsed).toHaveBeenLastCalledWith(true);
    expect(window.localStorage.getItem(SIDEBAR_WIDTH_KEY)).toBe("300");
    act(() => root.render(<App />));
    expect(sidebar.style.flex).toBe("0 0 0px");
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

  it("hides the player bar while the reader is visible", async () => {
    mockCurrentDocId = "doc-1";
    window.location.hash = "#/doc/doc-1";
    await act(async () => {
      root.render(<App />);
    });
    expect(container.querySelector('[data-testid="player-bar"]')).toBeNull();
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
