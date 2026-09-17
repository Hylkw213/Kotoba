import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";

/** `App.tsx` wires together a lot of real, store-backed components
 * (`Library`, `Upload`, `Reader`, `StatusBanner`, `SettingsDialog`) plus
 * live SSE subscriptions -- none of which this file cares about testing
 * (each has its own test file). This test is only about the sidebar's
 * "My Books"/"Library" tab switcher App.tsx itself owns, so every child
 * component and the SSE/store modules are replaced with light stand-ins
 * that just render an identifiable marker -- same "isolate the thing this
 * file actually tests" reasoning as mocking `usePlayerOptional`/
 * `useReaderStore` elsewhere in this repo, just at the component boundary
 * instead of the store boundary since `App` itself has no store logic of
 * its own to exercise. */

vi.mock("./store/reader", () => ({
  useReaderStore: (selector: (s: Record<string, unknown>) => unknown) =>
    selector({
      loadLibrary: vi.fn(),
      openDocument: vi.fn(),
      closeDocument: vi.fn(),
      onExtractProgress: vi.fn(),
      onExtractDone: vi.fn(),
      onExtractFailed: vi.fn(),
      loadEngines: vi.fn(),
      applyEngineStatus: vi.fn(),
      engines: [],
      currentDocId: null,
      currentDoc: null,
    }),
}));

vi.mock("./api/sse", () => ({
  subscribeToEvents: () => ({ close: () => {} }),
  docEventsUrl: (id: string) => `/api/docs/${id}/events`,
  globalEventsUrl: () => "/api/events",
}));

vi.mock("./components/StatusBanner", () => ({
  StatusBanner: () => <div data-testid="status-banner" />,
}));
vi.mock("./components/Upload", () => ({
  Upload: () => <div data-testid="upload" />,
}));
vi.mock("./components/Library", () => ({
  Library: () => <div data-testid="library" />,
}));
vi.mock("./components/LibraryFolder", () => ({
  LibraryFolder: () => <div data-testid="library-folder" />,
}));
vi.mock("./components/Reader", () => ({
  Reader: () => <div data-testid="reader" />,
}));
vi.mock("./components/SettingsDialog", () => ({
  SettingsDialog: () => <div data-testid="settings-dialog" />,
}));

describe("App sidebar tabs (My Books / Library)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    window.location.hash = "";
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it('defaults to the "My Books" tab (upload + Library grid), with "Library" inactive', async () => {
    await act(async () => {
      root.render(<App />);
    });

    expect(container.querySelector('[data-testid="upload"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="library"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="library-folder"]')).toBeNull();

    const tabs = Array.from(container.querySelectorAll<HTMLButtonElement>(".sidebar-tab"));
    expect(tabs.map((t) => t.textContent)).toEqual(["My Books", "Library"]);
    expect(tabs[0].classList.contains("active")).toBe(true);
    expect(tabs[1].classList.contains("active")).toBe(false);
  });

  it('switching to the "Library" tab shows LibraryFolder and hides Upload/Library', async () => {
    await act(async () => {
      root.render(<App />);
    });

    const libraryTab = Array.from(container.querySelectorAll<HTMLButtonElement>(".sidebar-tab")).find(
      (t) => t.textContent === "Library",
    )!;
    await act(async () => {
      libraryTab.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });

    expect(container.querySelector('[data-testid="library-folder"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="upload"]')).toBeNull();
    expect(container.querySelector('[data-testid="library"]')).toBeNull();
    expect(libraryTab.classList.contains("active")).toBe(true);
  });

  it('switching back to "My Books" restores upload + Library and hides LibraryFolder', async () => {
    await act(async () => {
      root.render(<App />);
    });

    const [myBooksTab, libraryTab] = Array.from(
      container.querySelectorAll<HTMLButtonElement>(".sidebar-tab"),
    );
    await act(async () => {
      libraryTab.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    await act(async () => {
      myBooksTab.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });

    expect(container.querySelector('[data-testid="upload"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="library"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="library-folder"]')).toBeNull();
    expect(myBooksTab.classList.contains("active")).toBe(true);
  });
});
