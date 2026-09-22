import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../../src/api/types";
import { MobileLibrary } from "./MobileLibrary";

/**
 * `MobileLibrary` is deliberately thin: a search box plus the real
 * `src/components/Library.tsx` grid, unmodified (see that component's own
 * test file for its own behavior -- badges, per-card menu, etc.). This
 * file only covers what's actually MobileLibrary's own logic: the search
 * query -> `filter` predicate it hands to `Library`, and that `onSelect`
 * passes straight through. `Library` itself is replaced with a
 * prop-capturing stand-in, same approach `App.test.tsx` uses for the
 * desktop "Documents" tab.
 */

let capturedFilter: ((doc: Document) => boolean) | undefined;
let capturedOnSelect: ((id: string) => void) | undefined;
let capturedEmptyMessage: string | undefined;

vi.mock("../../src/components/Library", () => ({
  Library: (props: {
    onSelect: (id: string) => void;
    filter?: (doc: Document) => boolean;
    emptyMessage?: string;
  }) => {
    capturedFilter = props.filter;
    capturedOnSelect = props.onSelect;
    capturedEmptyMessage = props.emptyMessage;
    return <div data-testid="library-stand-in" />;
  },
}));

function testDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-a",
    title: "Foundation",
    filename: "foundation.pdf",
    format: "pdf",
    page_count: 1,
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
    background_synthesis: false,
    finished: false,
    deleted_at: null,
    ...overrides,
  } as Document;
}

describe("MobileLibrary", () => {
  let root: Root;
  let container: HTMLDivElement;
  const onSelect = vi.fn();

  beforeEach(() => {
    capturedFilter = undefined;
    capturedOnSelect = undefined;
    capturedEmptyMessage = undefined;
    onSelect.mockReset();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
  });

  it("passes no filter (shows everything) with an empty search box", async () => {
    await act(async () => {
      root.render(<MobileLibrary onSelect={onSelect} />);
    });
    expect(capturedFilter).toBeUndefined();
    expect(capturedOnSelect).toBe(onSelect);
  });

  // React tracks a controlled input's value via a hidden property the
  // native `value` setter updates -- assigning `input.value = ...`
  // directly (jsdom's own property) leaves React thinking nothing
  // changed, so `onChange` never fires. Go through the native prototype
  // setter instead -- the same workaround `SettingsDialog.test.tsx` uses.
  function typeInto(input: HTMLInputElement, value: string): void {
    const nativeSetter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")!.set!;
    nativeSetter.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  }

  it("typing a query filters by title, case-insensitively", async () => {
    await act(async () => {
      root.render(<MobileLibrary onSelect={onSelect} />);
    });
    const input = container.querySelector<HTMLInputElement>(".mobile-library-search")!;
    await act(async () => {
      typeInto(input, "FOUND");
    });

    expect(capturedFilter).toBeDefined();
    expect(capturedFilter!(testDoc({ title: "Foundation" }))).toBe(true);
    expect(capturedFilter!(testDoc({ title: "Dune" }))).toBe(false);
    expect(capturedEmptyMessage).toMatch(/No books match/);
  });

  it("clearing the query drops the filter again", async () => {
    await act(async () => {
      root.render(<MobileLibrary onSelect={onSelect} />);
    });
    const input = container.querySelector<HTMLInputElement>(".mobile-library-search")!;
    await act(async () => {
      typeInto(input, "abc");
    });
    expect(capturedFilter).toBeDefined();

    await act(async () => {
      typeInto(input, "");
    });
    expect(capturedFilter).toBeUndefined();
  });
});
