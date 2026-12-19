// @vitest-environment jsdom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { useOpenedFiles } from "./useOpenedFiles";

afterEach(() => {
  delete window.kotobaDesktop;
});

it("handles files opened before and after the page loaded", async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  let news: { docId: string | null; changed: boolean } = { docId: "doc-1", changed: true };
  let changed: (() => void) | null = null;
  window.kotobaDesktop = {
    pickFolder: async () => null,
    openedFiles: {
      take: async () => {
        const n = news;
        news = { docId: null, changed: false };
        return n;
      },
      onChanged: (cb) => {
        changed = cb;
        return () => (changed = null);
      },
    },
  };
  const onOpen = vi.fn();
  const onLibraryChanged = vi.fn();
  function Probe() {
    useOpenedFiles({ onOpen, onLibraryChanged });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Probe />));
  expect(onOpen.mock.calls).toEqual([["doc-1"]]);
  expect(onLibraryChanged).toHaveBeenCalledTimes(1);

  news = { docId: null, changed: true };
  await act(async () => changed!());
  expect(onOpen).toHaveBeenCalledTimes(1);
  expect(onLibraryChanged).toHaveBeenCalledTimes(2);

  act(() => root.unmount());
  expect(changed).toBeNull();
});
