import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../../src/api/types";

/**
 * `MobileApp.tsx` wires together a lot of real, store-backed pieces
 * (hash routing, two SSE subscriptions, SW registration) plus the two
 * heavy child views -- mirrors `App.test.tsx`'s own approach exactly:
 * `MobileLibrary`/`MobileReader` are replaced with light, prop-capturing
 * stand-ins (each has its own test file) so this file only exercises
 * `MobileApp`'s own composition/routing logic.
 */

const state = vi.hoisted(() => ({
  documents: [] as Document[],
  loadLibrary: vi.fn(),
  loadEngines: vi.fn(),
  openDocument: vi.fn(),
  closeDocument: vi.fn(),
  onExtractProgress: vi.fn(),
  onExtractDone: vi.fn(),
  onExtractFailed: vi.fn(),
  applyEngineStatus: vi.fn(),
  currentDocId: null as string | null,
}));

vi.mock("../../src/store/reader", () => ({
  useReaderStore: (selector: (s: typeof state) => unknown) => selector(state),
}));

vi.mock("../../src/api/sse", () => ({
  subscribeToEvents: () => ({ close: () => {} }),
  docEventsUrl: (id: string) => `/api/docs/${id}/events`,
  globalEventsUrl: () => "/api/events",
}));

const mockRegisterServiceWorker = vi.fn();
vi.mock("../offline/register", () => ({
  registerServiceWorker: (...args: unknown[]) => mockRegisterServiceWorker(...args),
  applyUpdate: vi.fn(),
}));

let capturedLibraryOnSelect: ((id: string) => void) | null = null;
vi.mock("./MobileLibrary", () => ({
  MobileLibrary: (props: { onSelect: (id: string) => void }) => {
    capturedLibraryOnSelect = props.onSelect;
    return <div data-testid="mobile-library" />;
  },
}));

let capturedReaderOnClose: (() => void) | null = null;
vi.mock("./MobileReader", () => ({
  MobileReader: (props: { onClose: () => void }) => {
    capturedReaderOnClose = props.onClose;
    return <div data-testid="mobile-reader" />;
  },
}));

import { MobileApp } from "./MobileApp";

/** jsdom implements no `matchMedia` at all (not even a stub) -- confirmed
 * directly against this repo's jsdom version, not assumed. `MobileApp`
 * reads it (display-mode/coarse-pointer aren't relevant to IT, but the
 * install-prompt `standalone` check is) synchronously during render, so
 * every test needs a minimal fake before mounting. Matches `false` for
 * every query, which is what a real desktop-browser-under-test would
 * report for `(display-mode: standalone)` anyway. */
function stubMatchMedia(): void {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })) as unknown as typeof window.matchMedia;
}

describe("MobileApp", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    stubMatchMedia();
    window.location.hash = "";
    window.localStorage.clear();
    state.documents = [];
    state.currentDocId = null;
    mockRegisterServiceWorker.mockReset();
    mockRegisterServiceWorker.mockResolvedValue({
      registration: {} as ServiceWorkerRegistration,
      persisted: true,
    });
    capturedLibraryOnSelect = null;
    capturedReaderOnClose = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    window.location.hash = "";
    window.localStorage.clear();
  });

  it("shows the library with no doc open, and the reader (never both) once the hash names one", async () => {
    await act(async () => {
      root.render(<MobileApp />);
    });
    expect(container.querySelector('[data-testid="mobile-library"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="mobile-reader"]')).toBeNull();

    window.location.hash = "#/doc/doc-a";
    await act(async () => {
      window.dispatchEvent(new Event("hashchange"));
    });

    expect(container.querySelector('[data-testid="mobile-reader"]')).not.toBeNull();
    expect(container.querySelector('[data-testid="mobile-library"]')).toBeNull();
  });

  it("opens the doc named by the initial hash on mount", async () => {
    window.location.hash = "#/doc/doc-b";
    await act(async () => {
      root.render(<MobileApp />);
    });
    expect(state.openDocument).toHaveBeenCalledWith("doc-b");
  });

  it("the reader's close callback clears the hash, returning to the library", async () => {
    window.location.hash = "#/doc/doc-b";
    await act(async () => {
      root.render(<MobileApp />);
    });
    expect(container.querySelector('[data-testid="mobile-reader"]')).not.toBeNull();

    act(() => {
      capturedReaderOnClose?.();
    });
    expect(window.location.hash).toBe("");
    expect(container.querySelector('[data-testid="mobile-library"]')).not.toBeNull();
  });

  it("selecting a book from the library navigates to its #/doc/<id> hash", async () => {
    await act(async () => {
      root.render(<MobileApp />);
    });
    act(() => {
      capturedLibraryOnSelect?.("doc-c");
    });
    expect(window.location.hash).toBe("#/doc/doc-c");
  });

  it("registers the service worker exactly once on mount", async () => {
    await act(async () => {
      root.render(<MobileApp />);
    });
    expect(mockRegisterServiceWorker).toHaveBeenCalledTimes(1);
  });

  it("reports offline-storage persistence once registration resolves", async () => {
    await act(async () => {
      root.render(<MobileApp />);
    });
    // Open the overflow menu, where persistence status is surfaced.
    const trigger = container.querySelector<HTMLButtonElement>(".mobile-app-menu-trigger")!;
    act(() => {
      trigger.click();
    });
    const menu = container.querySelector(".mobile-app-menu");
    expect(menu?.textContent).toMatch(/is persisted/);
  });
});
