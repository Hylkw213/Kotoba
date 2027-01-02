import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import type { Document, Engine, GenerationState, SynthesisProgress } from "../api/types";
import { sectionsFor } from "../lib/libraryGrouping";
import { Library } from "./Library";
import { useModelsStore } from "../store/models";
import { useRecordingsStore } from "../store/recordings";
import { LONG_PRESS_MS } from "../lib/longPress";

// The dialog has its own tests; here it only shows which books it got.
vi.mock("./PrepareDialog", () => ({
  PrepareDialog: ({ doc, docs, onPrepared }: { doc?: Document; docs?: Document[]; onPrepared?: () => void }) => (
    <div className="prepare-dialog" data-ids={(docs ?? (doc ? [doc] : [])).map((d) => d.id).join(",")}>
      <button type="button" className="test-prepare-confirm" onClick={() => onPrepared?.()} />
    </div>
  ),
}));

let documents: Document[] = [];
let engines: Engine[] = [];
let synthesisProgress: Record<string, SynthesisProgress> = {};
let generation: GenerationState | null = null;
let loadedDocId: string | null = null;
const removeDocument = vi.fn();
const reextractDocument = vi.fn();
const updateDocumentSettingsById = vi.fn(async () => {});
const updateDocumentDetails = vi.fn(async () => {});
const setNotice = vi.fn();
const moveToLibrary = vi.fn(async (_id: string) => {});
const refreshSynthesisProgress = vi.fn();
const enqueueGeneration = vi.fn();
const dequeueGeneration = vi.fn();
const enqueueGenerationBatch = vi.fn(async () => {});

// A hand-rolled mock rather than the real zustand store: the selector
// form (`useReaderStore((s) => ...)`) AND `useReaderStore.getState()` (used
// by the library's fallback poll interval) both need to read the same
// mutable test state below.
vi.mock("../store/reader", () => {
  function state() {
    return {
      documents,
      currentDocId: loadedDocId,
      engines,
      synthesisProgress,
      generation,
      removeDocument,
      reextractDocument,
      refreshSynthesisProgress,
      updateDocumentSettingsById,
      updateDocumentDetails,
      moveToLibrary,
      setNotice,
      enqueueGeneration,
      dequeueGeneration,
      enqueueGenerationBatch,
    };
  }
  function useReaderStore(selector: (s: ReturnType<typeof state>) => unknown) {
    return selector(state());
  }
  useReaderStore.getState = state;
  return { useReaderStore };
});

/** Wraps a single doc's queue entry (or none) into a minimal `GenerationState`
 * -- everything this component reads off `generation` is the `items` lookup
 * by `doc_id` (see `generationQueueItem` in `Library.tsx`), so the rest of
 * the shape doesn't matter for these tests. `state` defaults from `position`
 * for the common case (position 0 = generating) but can be overridden
 * explicitly -- see the "queued at position > 0 but actually generating"
 * test below, which is exactly the bug this component's `state`-based (not
 * `position`-based) badge/menu logic fixes: a playing document jumping the
 * queue doesn't have to be at position 0 to be the one really generating. */
function generationWith(
  item: { doc_id: string; position: number; state?: "generating" | "queued" } | null,
): GenerationState {
  return {
    paused: false,
    vram_pressure: false,
    downloads_paused: false,
    can_prepare_now: true,
    listened_doc_id: null,
    active_doc_id: item ? item.doc_id : null,
    playing_doc_id: null,
    items: item
      ? [
          {
            doc_id: item.doc_id,
            title: "t",
            position: item.position,
            state: item.state ?? (item.position === 0 ? "generating" : "queued"),
            engine_id: "kokoro",
            voice_id: "af_heart",
            total: 10,
            ready: 2,
            failed: 0,
            fraction: 0.2,
            remaining: 8,
            eta_s: null,
            waits_for_voice: false,
          },
        ]
      : [],
    playing_item: null,
    rate_chunks_per_s: null,
    remaining_total: item ? 8 : 0,
    eta_s: null,
  };
}

function testDoc(overrides: Partial<Document> = {}): Document {
  return {
    id: "doc-a",
    title: "outline",
    filename: "outline.pdf",
    format: "pdf",
    page_count: 42,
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
    readable: false,
    collection_ids: [],
    ...overrides,
  };
}

/** Opens the hamburger menu for the given doc id and returns its dropdown
 * panel (menu items are only in the DOM while open -- see Library.tsx). */
function openMenu(container: HTMLDivElement, docId: string): HTMLDivElement {
  const card = container.querySelector<HTMLElement>(`.library-item[data-doc-id="${docId}"]`);
  const button = card?.querySelector<HTMLButtonElement>(".library-item-menu-button");
  act(() => {
    button?.click();
  });
  return card!.querySelector<HTMLDivElement>(".library-item-menu-dropdown")!;
}

function testEngine(): Engine {
  return {
    id: "kokoro",
    display_name: "Kokoro",
    coresident: true,
    default_voice: "af_heart",
    availability: "ready",
    loaded: true,
    warm: true,
    device: "cuda:0",
    progress: null,
    error: null,
    max_chars: 300,
    supports_speed: true,
    timing_source: "native",
    license: "Apache-2.0",
    voices: [{ id: "af_heart", name: "Heart" }],
  };
}

describe("Library item meta line", () => {
  let root: Root;
  let container: HTMLDivElement;
  // The page count / upload date / engine detail lives in the card tooltip
  // ("title\ndetail"); the visible line stays short.
  const tooltipDetail = () => container.querySelector(".library-item")?.getAttribute("title")?.split("\n")[1];

  beforeEach(() => {
    // `formatRelativeDate` defaults to `new Date()` — pin the clock so
    // these "N days ago" assertions don't depend on the real wall clock.
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-09-13T12:00:00Z"));
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
    removeDocument.mockClear();
    reextractDocument.mockClear();
    refreshSynthesisProgress.mockClear();
    vi.useRealTimers();
  });

  it("shows page count and a relative upload date", () => {
    documents = [testDoc()];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const meta = tooltipDetail();
    expect(meta).toBe("42 pages · uploaded 5 days ago");
  });

  it("uses singular 'page' for a one-page document", () => {
    documents = [testDoc({ page_count: 1 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(tooltipDetail()).toBe("1 page · uploaded 5 days ago");
  });

  it("omits the page count when unknown", () => {
    documents = [testDoc({ page_count: null })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(tooltipDetail()).toBe("uploaded 5 days ago");
  });

  it("appends the current engine and voice once set", () => {
    engines = [testEngine()];
    documents = [testDoc({ engine_id: "kokoro", voice_id: "af_heart" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(tooltipDetail()).toBe(
      "42 pages · uploaded 5 days ago · Kokoro · Heart",
    );
  });

  it("uses 'sections' instead of 'pages' for an epub document", () => {
    documents = [testDoc({ format: "epub", page_count: 3 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(tooltipDetail()).toBe(
      "3 sections · uploaded 5 days ago",
    );
  });

  it("keeps the visible line short: no format chip, no 'N pages · uploaded' text, just the format as plain meta", () => {
    documents = [testDoc({ format: "epub", page_count: 3 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-format-badge")).toBeNull();
    expect(container.querySelector(".library-item-title")?.textContent).toBe("outline");
    expect(container.querySelector(".library-item-meta")?.textContent).toBe("EPUB");
    expect(container.querySelector(".library-item-info")?.textContent).not.toContain("uploaded");
    expect(container.querySelector(".library-item")?.getAttribute("title")).toContain("3 sections");
  });

  it("calls a book whose text was made from its audio an audiobook, not by the format of that text", () => {
    documents = [testDoc({ format: "md" })];
    useRecordingsStore.setState({ byDoc: { [documents[0].id]: { status: "ready", own_text: true } as never } });
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-meta")?.textContent).toBe("Audiobook");
    act(() => useRecordingsStore.setState({ byDoc: {} }));
  });
});

describe("Library cover art", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
  });

  it("renders an <img> pointed at the cover URL when has_cover is true", () => {
    documents = [testDoc({ id: "doc-a", has_cover: true })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    const img = container.querySelector<HTMLImageElement>("img.ui-cover-image");
    expect(img).toBeTruthy();
    expect(img?.getAttribute("src")).toBe("/api/docs/doc-a/cover");
    expect(img?.getAttribute("loading")).toBe("lazy");
    expect(container.querySelector(".ui-cover-blank")).toBeNull();
  });

  it("with a cover_version: placeholder first, then the cached object URL, with no network on remount", async () => {
    const { _resetCoverCache } = await import("../lib/coverCache");
    _resetCoverCache();
    URL.createObjectURL = vi.fn(() => "blob:cover-a");
    URL.revokeObjectURL = vi.fn();
    vi.stubGlobal("Image", class { src = ""; decode() { return Promise.resolve(); } });
    const fetchMock = vi.fn(async () => new Response("x"));
    vi.stubGlobal("fetch", fetchMock);
    documents = [testDoc({ id: "doc-a", has_cover: true, cover_version: 42 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector("img.ui-cover-image")).toBeNull();
    await act(async () => {
      await new Promise((r) => setTimeout(r, 10));
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/api/docs/doc-a/cover?v=42");
    expect(container.querySelector("img.ui-cover-image")?.getAttribute("src")).toBe("blob:cover-a");
    act(() => root.unmount());
    root = createRoot(container);
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector("img.ui-cover-image")?.getAttribute("src")).toBe("blob:cover-a");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
  });

  it("renders a placeholder box (no <img>) when has_cover is false", () => {
    documents = [testDoc({ has_cover: false })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    expect(container.querySelector("img.ui-cover-image")).toBeNull();
    expect(container.querySelector(".ui-cover-blank")).toBeTruthy();
  });

  it("draws a typographic cover (the title on a neutral tile) when there is no cover art", () => {
    documents = [testDoc({ title: "The Culture Map", has_cover: false })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".ui-cover-title")?.textContent).toBe(
      "The Culture Map",
    );
  });

  it("falls back to the placeholder when the cover image fails to load despite has_cover", () => {
    documents = [testDoc({ has_cover: true })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    const img = container.querySelector<HTMLImageElement>("img.ui-cover-image");
    expect(img).toBeTruthy();
    act(() => {
      img!.dispatchEvent(new Event("error", { bubbles: true }));
    });

    expect(container.querySelector("img.ui-cover-image")).toBeNull();
    expect(container.querySelector(".ui-cover-blank")).toBeTruthy();
  });

  it("swaps the placeholder for an <img> once has_cover flips true (e.g. via onCoverReady)", () => {
    documents = [testDoc({ id: "doc-a", has_cover: false })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector("img.ui-cover-image")).toBeNull();
    expect(container.querySelector(".ui-cover-blank")).toBeTruthy();

    // Simulates what `onCoverReady` does to the store: patch just this
    // document's `has_cover`, no refetch.
    documents = [testDoc({ id: "doc-a", has_cover: true })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    const img = container.querySelector<HTMLImageElement>("img.ui-cover-image");
    expect(img).toBeTruthy();
    expect(img?.getAttribute("src")).toBe("/api/docs/doc-a/cover");
    expect(container.querySelector(".ui-cover-blank")).toBeNull();
  });
});

describe("Library re-extract action", () => {
  let root: Root;
  let container: HTMLDivElement;
  const originalConfirm = window.confirm;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
    removeDocument.mockClear();
    reextractDocument.mockClear();
    refreshSynthesisProgress.mockClear();
    window.confirm = originalConfirm;
  });

  it("confirms, then calls reextractDocument with the doc id, without selecting the item", () => {
    window.confirm = vi.fn(() => true);
    const onSelect = vi.fn();
    documents = [testDoc({ id: "doc-a" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={onSelect} />);
    });

    const menu = openMenu(container, "doc-a");
    const button = menu.querySelector<HTMLButtonElement>('[data-action="reextract"]');
    expect(button?.textContent).toContain("Re-extract text");
    act(() => {
      button?.click();
    });

    expect(window.confirm).toHaveBeenCalledOnce();
    expect(reextractDocument).toHaveBeenCalledWith("doc-a");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it.each([
    [new api.ApiError(404, "document 'doc-a' has no stored source file"), "no longer has the file of"],
    [new Error("gone"), "Couldn't extract the text of"],
  ])("says so when that fails (%s)", async (err, said) => {
    window.confirm = vi.fn(() => true);
    reextractDocument.mockRejectedValueOnce(err);
    documents = [testDoc({ id: "doc-a" })];
    act(() => root.render(<Library currentDocId={null} onSelect={() => {}} />));
    const menu = openMenu(container, "doc-a");
    await act(async () => menu.querySelector<HTMLButtonElement>('[data-action="reextract"]')!.click());
    expect(setNotice).toHaveBeenLastCalledWith(expect.stringContaining(said));
  });

  it("does nothing when the confirm dialog is dismissed", () => {
    window.confirm = vi.fn(() => false);
    documents = [testDoc()];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    const menu = openMenu(container, "doc-a");
    act(() => {
      menu.querySelector<HTMLButtonElement>('[data-action="reextract"]')?.click();
    });

    expect(reextractDocument).not.toHaveBeenCalled();
  });

  it("disables the button while the document is already extracting", () => {
    documents = [testDoc({ status: "extracting" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    const menu = openMenu(container, "doc-a");
    const button = menu.querySelector<HTMLButtonElement>('[data-action="reextract"]');
    expect(button?.disabled).toBe(true);
  });
});

describe("Library delete button (upload vs. library-imported)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
  });

  it("shows the delete button for a plain upload (no library_book_id)", () => {
    documents = [testDoc({ library_book_id: null })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="delete"]')).toBeTruthy();
  });

  it("shows the delete button for a library-imported document too (the API ignores the file on later rescans)", () => {
    documents = [testDoc({ library_book_id: "Fiction/Foundation.epub" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="delete"]')).toBeTruthy();
    // The re-extract action stays available either way.
    expect(menu.querySelector('[data-action="reextract"]')).toBeTruthy();
  });
});

describe("Library status badge and the queue-aware generate menu (M11)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    enqueueGeneration.mockClear();
    dequeueGeneration.mockClear();
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
    generation = null;
  });

  it("shows a status badge for a failed document only", () => {
    documents = [
      testDoc({ id: "r", status: "ready" }),
      testDoc({ id: "q", status: "uploaded" }),
      testDoc({ id: "e", status: "extracting" }),
      testDoc({ id: "f", status: "failed" }),
    ];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const badgeFor = (id: string) =>
      container.querySelector(`.library-item[data-doc-id="${id}"] .cover-status:not(.queued)`)
        ?.textContent;
    expect(badgeFor("r")).toBeUndefined();
    expect(badgeFor("q")).toBeUndefined();
    expect(badgeFor("e")).toBeUndefined();
    expect(badgeFor("f")).toBe("failed");
  });

  // Three states, per the M11 queue spec: not queued at all, queued behind
  // others (position > 0), and the front of the queue (position 0) --
  // replacing the old boolean `background_synthesis`-only toggle, which
  // claimed "generating" for every opted-in book regardless of whether the
  // scheduler had actually gotten to it yet.

  it('not queued: menu offers "Prepare" and shows no badge', () => {
    documents = [testDoc({ id: "doc-a", status: "ready" })];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith(null);
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    expect(container.querySelector(".making-ring")).toBeNull();
    expect(container.querySelector(".cover-status.queued")).toBeNull();

    const menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="generate-next"]')).toBeNull();
    expect(menu.querySelector('[data-action="dequeue"]')).toBeNull();
    const btn = menu.querySelector<HTMLButtonElement>('[data-action="generate"]')!;
    expect(btn.textContent).toContain("Prepare");
    act(() => btn.click());
    expect(enqueueGeneration).toHaveBeenCalledWith("doc-a");
  });

  it("a book in progress always gets the dialog, to choose how much", () => {
    documents = [testDoc({ id: "doc-a", status: "ready", reading_progress: 0.87, position_sentence_id: "b1:s0" })];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith(null);
    act(() => root.render(<Library currentDocId={null} onSelect={() => {}} />));
    const menu = openMenu(container, "doc-a");
    act(() => menu.querySelector<HTMLButtonElement>('[data-action="generate"]')!.click());
    expect(enqueueGeneration).not.toHaveBeenCalled();
    expect(container.querySelector<HTMLElement>(".prepare-dialog")!.dataset.ids).toBe("doc-a");
  });

  it("a book prepared from the reading position on isn't stuck at the whole book's percentage", () => {
    documents = [
      testDoc({ id: "doc-a", status: "ready", background_synthesis: true, audio_mode: "full", prepare_from_sentence_id: "b1:s0" }),
    ];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith(null);
    act(() => root.render(<Library currentDocId={null} onSelect={() => {}} />));
    expect(container.querySelector(".library-item-info")!.textContent).toContain("Prepared");
    const menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="dequeue"]')!.textContent).toContain("Remove from Prepared");
    expect(menu.querySelector('[data-action="generate"]')).not.toBeNull(); // the whole book, still
  });

  it("Prepare opens the dialog with one model that has more than one voice", () => {
    documents = [testDoc({ id: "doc-a", status: "ready" })];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith(null);
    engines = [{ ...testEngine(), voices: [{ id: "af_heart", name: "Heart" }, { id: "af_bella", name: "Bella" }] } as Engine];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const menu = openMenu(container, "doc-a");
    act(() => menu.querySelector<HTMLButtonElement>('[data-action="generate"]')!.click());
    expect(enqueueGeneration).not.toHaveBeenCalled();
    expect(container.querySelector<HTMLElement>(".prepare-dialog")!.dataset.ids).toBe("doc-a");
    engines = [];
  });

  it('queued behind others (position > 0): shows "#N queued" and offers "Prepare next" + "Remove from queue"', () => {
    documents = [testDoc({ id: "doc-a", status: "ready" })];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith({ doc_id: "doc-a", position: 1 });
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    expect(container.querySelector(".cover-status.queued")?.textContent).toBe("Up next · #2");
    expect(container.querySelector(".making-ring")).toBeNull();

    let menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="generate"]')).toBeNull();
    const next = menu.querySelector<HTMLButtonElement>('[data-action="generate-next"]')!;
    expect(next.textContent).toContain("Prepare next");
    act(() => next.click());
    expect(enqueueGeneration).toHaveBeenCalledWith("doc-a", 0);

    // Picking a menu item closes the menu (see Library.tsx) -- reopen it
    // for the second action.
    menu = openMenu(container, "doc-a");
    const remove = menu.querySelector<HTMLButtonElement>('[data-action="dequeue"]')!;
    expect(remove.textContent).toContain("Remove from queue");
    act(() => remove.click());
    expect(dequeueGeneration).toHaveBeenCalledWith("doc-a");
  });

  it('at the front of the queue (position 0): shows the making-audio ring and offers only "Remove from queue"', () => {
    documents = [testDoc({ id: "doc-a", status: "ready" })];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith({ doc_id: "doc-a", position: 0 });
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    expect(container.querySelector(".making-ring")?.getAttribute("aria-label")).toBe("Preparing, 20%");
    expect(container.querySelector(".cover-status.queued")).toBeNull();

    const menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="generate-next"]')).toBeNull();
    expect(menu.querySelector('[data-action="dequeue"]')).toBeNull();
    const btn = menu.querySelector<HTMLButtonElement>('[data-action="generate"]')!;
    expect(btn.textContent).toContain("Remove from queue");
    act(() => btn.click());
    expect(dequeueGeneration).toHaveBeenCalledWith("doc-a");
  });

  it('queued at position > 0 but ACTUALLY generating (a playing doc jumped the queue): badge/menu key off state, not position', () => {
    // The real bug (spec point 3): a playing document outranks the queue
    // regardless of its own queue_position, so it can be the doc the
    // scheduler is truly dispatching for while sitting at position 2 in
    // the queue. Before this fix, Library.tsx keyed off `position === 0`
    // and would have wrongly shown "#3 queued" here and offered "Generate
    // next" instead of "Stop generating".
    documents = [testDoc({ id: "doc-a", status: "ready" })];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith({ doc_id: "doc-a", position: 2, state: "generating" });
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    expect(container.querySelector(".making-ring")?.getAttribute("aria-label")).toBe("Preparing, 20%");
    expect(container.querySelector(".cover-status.queued")).toBeNull();

    const menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="generate-next"]')).toBeNull();
    const btn = menu.querySelector<HTMLButtonElement>('[data-action="generate"]')!;
    expect(btn.textContent).toContain("Remove from queue");
  });

  it('queued at position 0 but NOT actually dispatching (e.g. paused): still reads "Up next · #1", not "generating"', () => {
    // The other half of the same bug: position 0 alone never means
    // "generating" now -- only an OBSERVED state="generating" does.
    documents = [testDoc({ id: "doc-a", status: "ready" })];
    synthesisProgress = { "doc-a": { total: 10, ready: 2, degraded: 0, fraction: 0.2 } as never };
    generation = generationWith({ doc_id: "doc-a", position: 0, state: "queued" });
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });

    expect(container.querySelector(".making-ring")).toBeNull();
    expect(container.querySelector(".cover-status.queued")?.textContent).toBe("Up next · #1");
  });

  it("hides the generate menu entirely once a book is fully generated, and for docs that aren't ready", () => {
    documents = [testDoc({ id: "done", status: "ready" }), testDoc({ id: "x", status: "extracting" })];
    synthesisProgress = { done: { total: 10, ready: 10, degraded: 0, fraction: 1 } as never };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const menu = openMenu(container, "done");
    expect(menu.querySelector('[data-action="generate"]')).toBeNull();
  });
});

describe("Library mark-as-finished toggle", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    updateDocumentSettingsById.mockClear();
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
  });

  it("marks a ready book finished, then back to unfinished", () => {
    documents = [testDoc({ id: "doc-a", status: "ready", finished: false })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    let menu = openMenu(container, "doc-a");
    let btn = menu.querySelector<HTMLButtonElement>('[data-action="finished"]')!;
    expect(btn.textContent).toContain("Mark as finished");
    act(() => btn.click());
    expect(updateDocumentSettingsById).toHaveBeenCalledWith("doc-a", { finished: true });

    documents = [testDoc({ id: "doc-a", status: "ready", finished: true })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    menu = openMenu(container, "doc-a");
    btn = menu.querySelector<HTMLButtonElement>('[data-action="finished"]')!;
    expect(btn.textContent).toContain("Mark as unfinished");
    act(() => btn.click());
    expect(updateDocumentSettingsById).toHaveBeenLastCalledWith("doc-a", { finished: false });
  });

  it("says so when that fails", async () => {
    updateDocumentSettingsById.mockRejectedValueOnce(new Error("gone"));
    documents = [testDoc({ id: "doc-a", status: "ready", finished: false })];
    act(() => root.render(<Library currentDocId={null} onSelect={() => {}} />));
    const menu = openMenu(container, "doc-a");
    await act(async () => menu.querySelector<HTMLButtonElement>('[data-action="finished"]')!.click());
    expect(setNotice).toHaveBeenLastCalledWith(expect.stringMatching(/^Couldn't mark “.*” as finished\. Try again\.$/));
  });

  it("hides the finished toggle for a doc that isn't ready", () => {
    documents = [testDoc({ id: "doc-a", status: "extracting" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const menu = openMenu(container, "doc-a");
    expect(menu.querySelector('[data-action="finished"]')).toBeNull();
  });

  it("shows 'Finished' independent of reading_progress", () => {
    documents = [testDoc({ reading_progress: 0.1, finished: true })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-reading")?.textContent).toBe("Finished");
  });
});

describe("Library hamburger menu open/close", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
  });

  it("does not select the card when the hamburger button is clicked", () => {
    const onSelect = vi.fn();
    documents = [testDoc({ id: "doc-a" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={onSelect} />);
    });
    openMenu(container, "doc-a");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("opens the same menu on right-click, without selecting the book", () => {
    const onSelect = vi.fn();
    documents = [testDoc({ id: "doc-a" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={onSelect} />);
    });
    const card = container.querySelector('[data-doc-id="doc-a"]')!;
    const event = new MouseEvent("contextmenu", { bubbles: true, cancelable: true });
    act(() => {
      card.dispatchEvent(event);
    });
    expect(event.defaultPrevented).toBe(true);
    expect(container.querySelector(".library-item-menu-dropdown")).toBeTruthy();
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("closes on an outside click", () => {
    documents = [testDoc({ id: "doc-a" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    openMenu(container, "doc-a");
    expect(container.querySelector(".library-item-menu-dropdown")).toBeTruthy();
    act(() => {
      document.body.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true }));
    });
    expect(container.querySelector(".library-item-menu-dropdown")).toBeNull();
  });

  it("closes on Escape", () => {
    documents = [testDoc({ id: "doc-a" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    openMenu(container, "doc-a");
    act(() => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(container.querySelector(".library-item-menu-dropdown")).toBeNull();
  });
});

describe("Library filter/emptyMessage props", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
  });

  it("restricts the grid to documents matching filter", () => {
    documents = [testDoc({ id: "doc-a", library_book_id: null }), testDoc({ id: "doc-b", library_book_id: "x.epub" })];
    act(() => {
      root.render(
        <Library currentDocId={null} onSelect={() => {}} filter={(d) => d.library_book_id != null} />,
      );
    });
    const titles = Array.from(container.querySelectorAll(".library-item-title")).map((el) => el.textContent);
    expect(titles).toEqual(["outline"]);
  });

  it("shows a custom emptyMessage when the filtered set is empty", () => {
    documents = [testDoc({ library_book_id: null })];
    act(() => {
      root.render(
        <Library
          currentDocId={null}
          onSelect={() => {}}
          filter={(d) => d.library_book_id != null}
          emptyMessage="No library books yet."
        />,
      );
    });
    expect(container.querySelector(".ui-empty-state")?.textContent).toBe("No library books yet.");
  });
});

function testProgress(overrides: Partial<SynthesisProgress> = {}): SynthesisProgress {
  return {
    engine_id: "kokoro",
    voice_id: "af_heart",
    total: 100,
    ready: 0,
    degraded: 0,
    failed: 0,
    pending: 100,
    synthesizing: 0,
    fraction: 0,
    per_chapter: [],
    ...overrides,
  };
}

describe("Library synthesis progress bar", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
    engines = [];
    synthesisProgress = {};
    removeDocument.mockClear();
    reextractDocument.mockClear();
    refreshSynthesisProgress.mockClear();
  });

  it("shows nothing about generation when the book isn't opted in, whatever the coverage", () => {
    documents = [testDoc({ background_synthesis: false })];
    for (const fraction of [0, 0.17, 1]) {
      synthesisProgress = { "doc-a": testProgress({ fraction, ready: Math.round(fraction * 100) }) };
      act(() => {
        root.render(<Library currentDocId={null} onSelect={() => {}} />);
      });
      expect(container.querySelector(".making-ring")).toBeNull();
      expect(container.querySelector(".library-item-download")).toBeNull();
      expect(container.textContent).not.toMatch(/generated|Downloading|Prepared/);
    }
  });

  it("downloading: ring on the cover plus 'Downloading N%', with chunk counts in the tooltip", () => {
    documents = [testDoc({ background_synthesis: true })];
    generation = generationWith({ doc_id: "doc-a", position: 0 });
    synthesisProgress = { "doc-a": testProgress({ fraction: 0.5, ready: 40, degraded: 10 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const label = container.querySelector(".library-item-download")!;
    expect(label.textContent).toBe("Preparing 50%");
    expect(label.getAttribute("title")).toBe("50 / 100 chunks prepared");
    // The making-audio ring carries the same percentage, with an accessible name.
    const ring = container.querySelector(".making-ring")!;
    expect(ring.getAttribute("role")).toBe("img");
    expect(ring.getAttribute("aria-label")).toBe("Preparing, 50%");
    expect(ring.querySelector(".ui-progress-ring-fill")).not.toBeNull();
  });

  it("downloading: opted in via the queue alone (flag not yet patched) also counts", () => {
    documents = [testDoc({ background_synthesis: false })];
    generation = generationWith({ doc_id: "doc-a", position: 0 });
    synthesisProgress = { "doc-a": testProgress({ fraction: 0.17, ready: 17 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-download")?.textContent).toBe("Preparing 17%");
  });

  it("queued behind another book reads 'Queued', not a stuck percentage", () => {
    documents = [testDoc({ background_synthesis: true })];
    generation = generationWith({ doc_id: "doc-a", position: 2, state: "queued" });
    synthesisProgress = { "doc-a": testProgress({ fraction: 0.17, ready: 17 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-download")?.textContent).toBe("Up next · #3");
  });

  it("a paused queue reads 'Paused'", () => {
    documents = [testDoc({ background_synthesis: true })];
    generation = { ...generationWith({ doc_id: "doc-a", position: 0, state: "queued" })!, paused: true };
    synthesisProgress = { "doc-a": testProgress({ fraction: 0.17, ready: 17 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-download")?.textContent).toBe("Paused");
  });

  it("a book that is read on the CPU while the queue is held doesn't read 'Paused'", () => {
    documents = [testDoc({ background_synthesis: true })];
    generation = { ...generationWith({ doc_id: "doc-a", position: 0, state: "generating" })!, paused: true };
    synthesisProgress = { "doc-a": testProgress({ fraction: 0.17, ready: 17 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-download")?.textContent).toBe("Preparing 17%");
  });

  it("downloaded: no ring, 'Prepared' at 100%, and the menu offers 'Remove from Prepared'", () => {
    documents = [testDoc({ background_synthesis: true })];
    generation = generationWith(null);
    synthesisProgress = { "doc-a": testProgress({ fraction: 1, ready: 100 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-download")?.textContent).toBe("Prepared");
    expect(container.querySelector(".library-item-download")?.classList.contains("done")).toBe(true);
    expect(container.querySelector(".making-ring")).toBeNull();
    const menu = openMenu(container, "doc-a");
    const btn = menu.querySelector<HTMLButtonElement>('[data-action="dequeue"]')!;
    expect(btn.textContent).toContain("Remove from Prepared");
    act(() => btn.click());
    expect(dequeueGeneration).toHaveBeenCalledWith("doc-a");
  });

  it("shows nothing when opted in but there's no coverage data, or the doc has zero chunks", () => {
    documents = [testDoc({ background_synthesis: true })];
    synthesisProgress = {};
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".making-ring")).toBeNull();
    synthesisProgress = { "doc-a": testProgress({ total: 0, fraction: 1 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".making-ring")).toBeNull();
  });

  it("never shows the download indicator for a document that isn't ready yet, even with stale coverage data", () => {
    // The extraction status line (`ExtractionStatus`, see the "Library
    // extraction status line" tests below) DOES render a `.library-item-
    // progress` for an extracting doc -- this test is specifically about
    // the *synthesis* bar (`.library-item-progress-synthesis`), which
    // shouldn't, even with stale coverage data left over from a previous
    // extraction of the same doc.
    documents = [testDoc({ status: "extracting", background_synthesis: true })];
    synthesisProgress = { "doc-a": testProgress({ fraction: 0.4 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".making-ring")).toBeNull();
  });

  it("shows a one-line 'N% read' status from reading_progress", () => {
    documents = [testDoc({ reading_progress: 0.314 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-reading")?.textContent).toBe("31% read");
    expect(container.querySelector(".library-item-progress-reading")).toBeNull();
  });

  it("reads 'Finished' at 100% read", () => {
    documents = [testDoc({ reading_progress: 1 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-reading")?.textContent).toBe("Finished");
  });

  it("hides the reading status when there's no position (null or 0)", () => {
    documents = [testDoc({ id: "doc-a", reading_progress: null }), testDoc({ id: "doc-b", reading_progress: 0 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-reading")).toBeNull();
  });

  it("shows one status line: an active download wins over the reading position", () => {
    documents = [testDoc({ reading_progress: 0.5, background_synthesis: true })];
    generation = generationWith({ doc_id: "doc-a", position: 0 });
    synthesisProgress = { "doc-a": testProgress({ fraction: 0.17, ready: 17 }) };
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-download")?.textContent).toBe("Preparing 17%");
    expect(container.querySelector(".library-item-reading")).toBeNull();
    expect(container.querySelectorAll(".library-item-info > *").length).toBe(2); // title + one line
  });

  it("marks the loaded book with a play/pause badge on its cover (and no other)", () => {
    documents = [testDoc({ id: "doc-a" }), testDoc({ id: "doc-b" })];
    loadedDocId = "doc-a";
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelectorAll(".now-playing-badge").length).toBe(1);
    expect(container.querySelector('.library-item[data-doc-id="doc-a"] .now-playing-badge')?.getAttribute("aria-label")).toBe(
      "Paused",
    );
    loadedDocId = null;
  });

  it("refreshes synthesis progress for every ready document on mount", () => {
    documents = [testDoc({ id: "doc-a", status: "ready" }), testDoc({ id: "doc-b", status: "extracting" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(refreshSynthesisProgress).toHaveBeenCalledWith("doc-a");
    expect(refreshSynthesisProgress).not.toHaveBeenCalledWith("doc-b");
  });

  it("also asks for prepared books the filter leaves out: Prepared waits for the answer", () => {
    documents = [testDoc({ id: "doc-a", audio_mode: "full" }), testDoc({ id: "doc-b" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} filter={() => false} />);
    });
    expect(refreshSynthesisProgress.mock.calls).toEqual([["doc-a"]]);
  });
});

function cardOrder(container: HTMLDivElement): string[] {
  return Array.from(container.querySelectorAll(".library-item")).map(
    (el) => el.getAttribute("data-doc-id") ?? "",
  );
}

describe("Library grid ordering", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
  });

  it("keeps the order of the list whatever the status, so books stay where they are", () => {
    documents = [
      testDoc({ id: "f1", status: "failed" }),
      testDoc({ id: "r1", status: "ready" }),
      testDoc({ id: "u1", status: "uploaded" }),
      testDoc({ id: "e1", status: "extracting" }),
      testDoc({ id: "r2", status: "ready" }),
      testDoc({ id: "u2", status: "uploaded" }),
    ];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(cardOrder(container)).toEqual(["f1", "r1", "u1", "e1", "r2", "u2"]);
  });
});

describe("Library extraction status line", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
  });

  it("shows a stage label with a percent and a fill bar for 'blocks' (sentence-splitting)", () => {
    documents = [testDoc({ id: "doc-a", status: "extracting", extract_stage: "blocks", extract_pct: 45.2 })];
    act(() => {
      root.render(<Library currentDocId="doc-a" onSelect={() => {}} />);
    });
    const bar = container.querySelector(".library-item-progress-extraction");
    expect(bar?.querySelector(".library-item-progress-label")?.textContent).toBe("Splitting sentences 45%");
    expect(bar?.querySelector<HTMLDivElement>(".ui-progress-bar-fill")?.style.width).toBe("45.2%");
  });

  it("says so when the first chapters of a long book can be read already", () => {
    documents = [
      testDoc({ id: "doc-a", status: "extracting", readable: true, extract_stage: "blocks", extract_pct: 45.2 }),
    ];
    act(() => {
      root.render(<Library currentDocId="doc-a" onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-progress-label")?.textContent).toBe(
      "You can start reading \u00b7 rest 45%",
    );
  });

  it("shows a plain label with no bar for a stage with no percent yet", () => {
    documents = [testDoc({ id: "doc-a", status: "extracting", extract_stage: "extract", extract_pct: null })];
    act(() => {
      root.render(<Library currentDocId="doc-a" onSelect={() => {}} />);
    });
    const bar = container.querySelector(".library-item-progress-extraction");
    expect(bar?.querySelector(".library-item-progress-label")?.textContent).toBe("Reading file");
    expect(bar?.querySelector(".library-item-progress-track")).toBeNull();
  });

  it("falls back to 'Starting' before the first progress tick arrives", () => {
    documents = [testDoc({ id: "doc-a", status: "extracting", extract_stage: null, extract_pct: null })];
    act(() => {
      root.render(<Library currentDocId="doc-a" onSelect={() => {}} />);
    });
    expect(
      container.querySelector(".library-item-progress-extraction .library-item-progress-label")?.textContent,
    ).toBe("Starting");
  });

  it("shows no extraction status line for a ready/waiting/failed document", () => {
    documents = [testDoc({ id: "doc-a", status: "ready" })];
    act(() => {
      root.render(<Library currentDocId="doc-a" onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-progress-extraction")).toBeNull();
  });

  it("says that the open book is next", () => {
    documents = [testDoc({ id: "doc-a", status: "uploaded" })];
    act(() => {
      root.render(<Library currentDocId="doc-a" onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-progress-label")?.textContent).toBe("Next in line");
  });

  it("shows books that aren't open like any other, apart from the tooltip", () => {
    documents = [testDoc({ id: "doc-b", status: "extracting", extract_pct: 45 }), testDoc({ id: "doc-c", status: "uploaded" })];
    act(() => {
      root.render(<Library currentDocId="doc-a" onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-item-progress, .cover-status")).toBeNull();
    for (const card of container.querySelectorAll<HTMLElement>(".library-item")) {
      expect(card.querySelector(".library-item-meta")?.textContent).toBe("PDF");
      expect(card.title).toContain("getting ready");
    }
  });
});

describe("Library pending summary", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
  });

  it("counts the ready books of the whole library while anything is pending", () => {
    documents = [
      testDoc({ id: "e1", status: "extracting" }),
      testDoc({ id: "e2", status: "extracting" }),
      testDoc({ id: "u1", status: "uploaded" }),
      testDoc({ id: "u2", status: "uploaded" }),
      testDoc({ id: "u3", status: "uploaded" }),
      testDoc({ id: "r1", status: "ready" }),
      testDoc({ id: "f1", status: "failed" }),
    ];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} filter={(d) => d.id === "r1"} />);
    });
    expect(container.querySelector(".library-summary")?.textContent).toBe("Getting your books ready · 1 of 6");
  });

  it("hides the summary once nothing is extracting or waiting", () => {
    documents = [testDoc({ id: "r1", status: "ready" }), testDoc({ id: "f1", status: "failed" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-summary")).toBeNull();
  });
});

describe("Library author / series grouping and Edit details", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    updateDocumentDetails.mockClear();
  });

  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    documents = [];
  });

  it("groups by author with series in order, 'Book N of', and Unknown author last", () => {
    documents = [
      testDoc({ id: "x", title: "Orphan" }),
      testDoc({ id: "b2", title: "Second", author: "Isaac Asimov", series: "Foundation", series_index: 2 }),
      testDoc({ id: "b1", title: "First", author: "Isaac Asimov", series: "Foundation", series_index: 1 }),
      testDoc({ id: "a", title: "Alpha", author: "Ann Aardvark" }),
    ];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} arrange={(docs) => sectionsFor(docs, { sort: "author" })} />);
    });
    const heads = [...container.querySelectorAll(".library-section-heading")].map((h) => h.textContent);
    expect(heads).toEqual(["Ann Aardvark 1", "Isaac Asimov 2", "Unknown author 1"]);
    const ids = [...container.querySelectorAll<HTMLElement>(".library-item")].map((c) => c.dataset.docId);
    expect(ids).toEqual(["a", "b1", "b2", "x"]);
    expect(container.querySelector('[data-doc-id="b2"]')!.textContent).toContain("Book 2 of Foundation");
  });

  it("hides the books of folded groups, and folds them all", () => {
    documents = [testDoc({ id: "a", author: "One" }), testDoc({ id: "b", author: "Two" })];
    const onFold = vi.fn();
    const show = (folded: string[]) =>
      act(() => {
        root.render(
          <Library
            currentDocId={null}
            onSelect={() => {}}
            heading="All books"
            arrange={(docs) => sectionsFor(docs, { sort: "author" })}
            folded={new Set(folded)}
            onFold={onFold}
          />,
        );
      });
    const cards = () => [...container.querySelectorAll<HTMLElement>(".library-item")];
    const button = (text: string) => [...container.querySelectorAll("button")].find((b) => b.textContent?.startsWith(text))!;
    show([]);
    expect(cards().map((c) => c.dataset.docId)).toEqual(["a", "b"]);
    act(() => button("Two").click());
    expect(onFold).toHaveBeenLastCalledWith(["Two"], true);
    act(() => button("Collapse all").click());
    expect(onFold).toHaveBeenLastCalledWith(["One", "Two"], true);
    show(["Two"]);
    expect(cards().map((c) => c.dataset.docId)).toEqual(["a"]);
    show(["One", "Two"]);
    expect(cards()).toEqual([]);
    expect(button("Expand all")).toBeDefined();
  });

  it("has no section headers in the default order", () => {
    documents = [testDoc({ id: "a", author: "Zed" })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    expect(container.querySelector(".library-section-heading")).toBeNull();
  });

  it("Edit details saves only the changed fields", () => {
    documents = [testDoc({ id: "a", title: "Old", author: "Ann", series: "S", series_index: 1 })];
    act(() => {
      root.render(<Library currentDocId={null} onSelect={() => {}} />);
    });
    const menu = openMenu(container, "a");
    act(() => menu.querySelector<HTMLButtonElement>('[data-action="edit-details"]')!.click());
    const dialog = document.querySelector<HTMLElement>('[aria-label="Edit details"]')!;
    expect(dialog).not.toBeNull();
    const inputs = dialog.querySelectorAll<HTMLInputElement>("input");
    const setValue = (el: HTMLInputElement, v: string) => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      act(() => {
        setter.call(el, v);
        el.dispatchEvent(new Event("input", { bubbles: true }));
      });
    };
    setValue(inputs[0], "New title");
    setValue(inputs[3], "2");
    act(() => {
      dialog.querySelector<HTMLButtonElement>(".edit-details-save")!.click();
    });
    expect(updateDocumentDetails).toHaveBeenCalledWith("a", { title: "New title", series_index: 2 });
  });
});

describe("Library selection mode", () => {
  let root: Root;
  let container: HTMLDivElement;

  const ids = (n: number) => Array.from({ length: n }, (_, i) => `b${String(i).padStart(2, "0")}`);
  function setDocs(n: number, extra: (i: number) => Partial<Document> = () => ({})) {
    documents = ids(n).map((id, i) => testDoc({ id, title: `Book ${i}`, ...extra(i) }));
  }
  function render(props: Partial<React.ComponentProps<typeof Library>> = {}) {
    act(() => {
      root.render(<Library currentDocId={null} onSelect={onSelect} heading="All books" {...props} />);
    });
  }
  const onSelect = vi.fn();
  const check = (id: string) => container.querySelector<HTMLInputElement>(`[data-doc-id="${id}"] .library-item-check:not(.library-item-check-start)`)!;
  const card = (id: string) => container.querySelector<HTMLElement>(`[data-doc-id="${id}"]`)!;
  const click = (el: Element, init: MouseEventInit = {}) =>
    act(() => {
      el.dispatchEvent(new MouseEvent("click", { bubbles: true, ...init }));
    });
  const key = (k: string, init: KeyboardEventInit = {}) =>
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, ...init }));
    });
  const enter = () => act(() => void window.dispatchEvent(new Event("kotoba:select-books")));
  const bar = () => container.querySelector(".ui-action-bar");
  const btn = (label: string) =>
    Array.from(container.querySelectorAll<HTMLButtonElement>(".ui-action-bar button")).find((b) =>
      b.textContent?.trim().startsWith(label),
    )!;

  beforeEach(() => {
    vi.useFakeTimers();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.useRealTimers();
    documents = [];
    synthesisProgress = {};
    generation = null;
    enqueueGenerationBatch.mockClear();
    onSelect.mockClear();
  });

  it("enters via the event, hides the card menu, and exits on Escape", () => {
    setDocs(3);
    render();
    expect(check("b00")).toBeNull();
    enter();
    expect(check("b00").getAttribute("aria-label")).toBe("Select Book 0");
    expect(container.querySelector(".library-item-menu")).toBeNull();
    expect(bar()).not.toBeNull();
    key("Escape");
    expect(bar()).toBeNull();
    expect(check("b00")).toBeNull();
  });

  // jsdom has no PointerEvent; React listens by event name, so a MouseEvent does.
  const pointer = (el: Element, type: string, init: MouseEventInit = {}) =>
    act(() => void el.dispatchEvent(new MouseEvent(type, { bubbles: true, button: 0, ...init })));

  it("press and hold on a book starts selecting with it, and the release doesn't open it (#337)", () => {
    setDocs(3);
    render();
    pointer(card("b01"), "pointerdown");
    act(() => void vi.advanceTimersByTime(LONG_PRESS_MS));
    expect(bar()).not.toBeNull();
    expect(check("b01").checked).toBe(true);
    pointer(card("b01"), "pointerup");
    click(card("b01"));
    expect(onSelect).not.toHaveBeenCalled();
    expect(check("b01").checked).toBe(true);
    // In select mode a later hold toggles another book.
    pointer(card("b02"), "pointerdown");
    act(() => void vi.advanceTimersByTime(LONG_PRESS_MS));
    click(card("b02"));
    expect(check("b02").checked).toBe(true);
  });

  it("a short press, a drag or a hold on the ⋯ button doesn't start selecting (#337)", () => {
    setDocs(2);
    render();
    pointer(card("b00"), "pointerdown");
    act(() => void vi.advanceTimersByTime(LONG_PRESS_MS - 100));
    pointer(card("b00"), "pointerup");
    act(() => void vi.advanceTimersByTime(1000));
    expect(bar()).toBeNull();
    click(card("b00"));
    expect(onSelect).toHaveBeenCalledWith("b00");
    pointer(card("b00"), "pointerdown", { clientX: 0, clientY: 0 });
    pointer(card("b00"), "pointermove", { clientX: 30, clientY: 0 });
    act(() => void vi.advanceTimersByTime(1000));
    expect(bar()).toBeNull();
    pointer(card("b00").querySelector(".library-item-menu-button")!, "pointerdown");
    act(() => void vi.advanceTimersByTime(1000));
    expect(bar()).toBeNull();
  });

  it("the circle on a cover and Shift-click start selecting (#337)", () => {
    setDocs(3);
    render();
    click(card("b00").querySelector(".library-item-check-start")!);
    expect(onSelect).not.toHaveBeenCalled();
    expect(check("b00").checked).toBe(true);
    key("Escape");
    click(card("b02"), { shiftKey: true });
    expect(onSelect).not.toHaveBeenCalled();
    expect(check("b02").checked).toBe(true);
    expect(check("b00").checked).toBe(false);
  });

  it("works controlled: Escape reports the change; the bar has no Done, Prepare next or ⋯ (#337)", () => {
    setDocs(2);
    const onChange = vi.fn();
    render({ selecting: true, onSelectingChange: onChange });
    expect(btn("Done")).toBeUndefined();
    expect(btn("Prepare next")).toBeUndefined();
    expect(container.querySelector(".ui-action-bar [aria-label='More actions']")).toBeNull();
    key("Escape");
    expect(onChange).toHaveBeenCalledWith(false);
  });

  it("clicking a card toggles it instead of opening it", () => {
    setDocs(3);
    render();
    enter();
    click(card("b01"));
    expect(onSelect).not.toHaveBeenCalled();
    expect(check("b01").checked).toBe(true);
    expect(card("b01").classList.contains("selected")).toBe(true);
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("1 selected");
    click(card("b00"));
    click(check("b01"));
    expect(check("b01").checked).toBe(false);
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("1 selected");
    // Unticking the last book ends selecting (#337).
    click(card("b00"));
    expect(bar()).toBeNull();
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("Ctrl/Cmd-click on a card starts selecting with that book", () => {
    setDocs(3);
    render();
    click(card("b01"), { ctrlKey: true });
    expect(onSelect).not.toHaveBeenCalled();
    expect(bar()).not.toBeNull();
    expect(check("b01").checked).toBe(true);
    expect(check("b00").checked).toBe(false);
  });

  it("the card menu's Select starts selecting with that book", () => {
    setDocs(2);
    render();
    click(container.querySelector('[data-doc-id="b00"] .library-item-menu-button')!);
    click(container.querySelector('[data-action="select"]')!);
    expect(check("b00").checked).toBe(true);
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("1 selected");
  });

  it("a function header shares the selection (the Continue row)", () => {
    setDocs(3);
    render({
      header: (sel) => (
        <button
          type="button"
          className="test-header"
          data-selecting={String(sel.selecting)}
          data-selected={String(sel.isSelected("b02"))}
          onClick={() => (sel.selecting ? sel.toggle(documents[2], false) : sel.start(documents[2]))}
        />
      ),
    });
    const head = () => container.querySelector<HTMLElement>(".test-header")!;
    expect(head().dataset.selecting).toBe("false");
    click(head());
    expect(head().dataset.selecting).toBe("true");
    expect(head().dataset.selected).toBe("true");
    expect(check("b02").checked).toBe(true);
    click(card("b00"));
    click(head());
    expect(head().dataset.selected).toBe("false");
    expect(check("b02").checked).toBe(false);
  });

  it("says what was deleted when that was the last book here", async () => {
    setDocs(1);
    render();
    enter();
    click(card("b00"));
    removeDocument.mockImplementationOnce(async () => void (documents = []));
    click(btn("Delete"));
    await act(async () => btn("Delete").click());
    render();
    expect(container.querySelector(".library-card")).toBeNull();
    expect(container.querySelector(".toast")!.textContent).toContain("1 book moved to Trash");
  });

  it("says so when a book's menu couldn't delete it", async () => {
    setDocs(1);
    render();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    removeDocument.mockRejectedValueOnce(new Error("disk"));
    const item = openMenu(container, "b00").querySelector<HTMLElement>('[data-action="delete"]')!;
    await act(async () => item.click());
    expect(container.querySelector(".toast")!.textContent).toContain("Couldn't delete “Book 0”");
  });

  it("stops selecting when every selected book left the page, not when a search hides them", () => {
    setDocs(3);
    render({ uploads: true, filter: (d) => d.library_book_id == null });
    enter();
    click(card("b00"));
    render({ uploads: true, filter: () => false });
    render({ uploads: true, filter: (d) => d.library_book_id == null });
    expect(check("b00").checked).toBe(true);
    setDocs(3, (i) => ({ library_book_id: i === 0 ? "b00.epub" : null }));
    render({ uploads: true, filter: (d) => d.library_book_id == null });
    expect(bar()).toBeNull();
  });

  it("shift-click selects the range from the last click", () => {
    setDocs(6);
    render();
    enter();
    click(card("b01"));
    click(card("b04"), { shiftKey: true });
    expect(ids(6).map((id) => check(id).checked)).toEqual([false, true, true, true, true, false]);
  });

  it("Ctrl+A selects every visible book (not while typing in a text field)", () => {
    setDocs(4);
    render();
    enter();
    key("a", { ctrlKey: true });
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("4 selected");
    key("Escape");
    enter();
    const input = document.createElement("input");
    input.type = "text";
    document.body.appendChild(input);
    act(() => void input.dispatchEvent(new KeyboardEvent("keydown", { key: "a", ctrlKey: true, bubbles: true })));
    input.remove();
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("0 selected");
  });

  it("Select all in the heading respects the filter", () => {
    setDocs(5, (i) => ({ finished: i < 2 }));
    render({ filter: (d) => !d.finished });
    enter();
    click(container.querySelector<HTMLButtonElement>(".library-select-group")!);
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("3 selected");
    expect(check("b00")).toBeNull();
  });

  it("Prepare sends the not-yet-prepared ids in grid order, exits, and toasts", async () => {
    setDocs(4);
    synthesisProgress = { b01: { fraction: 1, ready: 5, degraded: 0, total: 5 } as SynthesisProgress };
    render();
    enter();
    key("a", { ctrlKey: true });
    expect(container.querySelector(".ui-action-bar-note")!.textContent).toContain("1 already prepared or queued");
    expect(btn("Prepare 3")).toBeTruthy();
    await act(async () => {
      btn("Prepare 3").click();
    });
    expect(enqueueGenerationBatch).toHaveBeenCalledWith(["b00", "b02", "b03"], null);
    expect(bar()).toBeNull();
    const toast = container.querySelector(".toast-region")!;
    expect(toast.getAttribute("aria-live")).toBe("polite");
    expect(toast.textContent).toContain("Preparing 3 books");
    expect(toast.textContent).toContain("View queue");
    act(() => void vi.advanceTimersByTime(6100));
    expect(container.querySelector(".toast")).toBeNull();
  });

  it("Prepare opens the Prepare dialog with one model that has more than one voice", () => {
    engines = [{ ...testEngine(), voices: [{ id: "af_heart", name: "Heart" }, { id: "af_bella", name: "Bella" }] } as Engine];
    try {
      setDocs(2);
      render();
      enter();
      key("a", { ctrlKey: true });
      click(btn("Prepare"));
      expect(enqueueGenerationBatch).not.toHaveBeenCalled();
      expect(container.querySelector<HTMLElement>(".prepare-dialog")!.dataset.ids).toBe("b00,b01");
    } finally {
      engines = [];
    }
  });

  it("Prepare opens the Prepare dialog for the books to prepare when there is a model to choose", () => {
    useModelsStore.setState({ models: [{ id: "voxcpm", optional: true } as never] });
    try {
      setDocs(3);
      synthesisProgress = { b01: { fraction: 1, ready: 5, degraded: 0, total: 5 } as SynthesisProgress };
      render();
      enter();
      key("a", { ctrlKey: true });
      click(btn("Prepare 2"));
      expect(enqueueGenerationBatch).not.toHaveBeenCalled();
      const dialog = container.querySelector<HTMLElement>(".prepare-dialog")!;
      expect(dialog.dataset.ids).toBe("b00,b02");
      // Escape belongs to the dialog: the selection stays.
      key("Escape");
      expect(bar()).not.toBeNull();
      click(container.querySelector(".test-prepare-confirm")!);
      expect(bar()).toBeNull();
      expect(container.querySelector(".prepare-dialog")).toBeNull();
      expect(container.querySelector(".toast-region")!.textContent).toContain("Preparing 2 books");
    } finally {
      useModelsStore.setState({ models: [] });
    }
  });

  it("asks first when more than 20 books would be prepared", async () => {
    setDocs(25);
    render();
    enter();
    key("a", { ctrlKey: true });
    click(btn("Prepare"));
    expect(enqueueGenerationBatch).not.toHaveBeenCalled();
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("Preparing 25 books can take hours on this computer. Prepare them?");
    click(btn("Cancel"));
    expect(enqueueGenerationBatch).not.toHaveBeenCalled();
    click(btn("Prepare"));
    await act(async () => {
      btn("Prepare").click();
    });
    expect(enqueueGenerationBatch).toHaveBeenCalledTimes(1);
    expect((enqueueGenerationBatch.mock.calls[0] as unknown[])[0]).toHaveLength(25);
  });

  it("Mark as finished updates every selected book", async () => {
    setDocs(3);
    render();
    enter();
    click(card("b00"));
    click(card("b02"));
    await act(async () => {
      btn("Mark as finished").click();
    });
    expect(updateDocumentSettingsById).toHaveBeenCalledWith("b00", { finished: true });
    expect(updateDocumentSettingsById).toHaveBeenCalledWith("b02", { finished: true });
    expect(updateDocumentSettingsById).not.toHaveBeenCalledWith("b01", expect.anything());
  });

  it("Delete asks first, then moves every selected book to Trash", async () => {
    removeDocument.mockClear();
    setDocs(3);
    render();
    enter();
    expect(btn("Delete").disabled).toBe(true);
    click(card("b00"));
    click(card("b02"));
    const labels = [...container.querySelectorAll(".ui-action-bar button")].map((b) => b.textContent);
    expect(labels.slice(-2)).toEqual(["Mark as finished", "Delete"]);
    click(btn("Delete"));
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("Move 2 books to Trash?");
    // Escape and Cancel only take the question away.
    key("Escape");
    expect(container.querySelector(".ui-action-bar-text")!.textContent).toContain("2 selected");
    click(btn("Delete"));
    click(btn("Cancel"));
    expect(removeDocument).not.toHaveBeenCalled();
    click(btn("Delete"));
    await act(async () => btn("Delete").click());
    expect(removeDocument.mock.calls.map((c) => c[0])).toEqual(["b00", "b02"]);
    expect(bar()).toBeNull();
  });

  it("moves uploads to All books, from the bar and from a book's menu", async () => {
    const move = moveToLibrary;
    try {
      setDocs(3);
      act(() => root.render(<Library currentDocId={null} onSelect={() => {}} uploads />));
      enter();
      click(card("b00"));
      click(card("b02"));
      await act(async () => btn("Move to All books").click());
      expect(move.mock.calls).toEqual([["b00"], ["b02"]]);
      expect(bar()).toBeNull();
      expect(setNotice).toHaveBeenLastCalledWith("Moving 2 books to All books");

      move.mockRejectedValue(new api.ApiError(409, "no library folder"));
      const item = () => openMenu(container, "b01").querySelector<HTMLElement>('[data-action="move-to-library"]');
      const move1 = item()!;
      await act(async () => move1.click());
      expect(move).toHaveBeenLastCalledWith("b01");
      expect(setNotice).toHaveBeenLastCalledWith("Choose a library folder in Settings first.");

      // Only on the Uploads page.
      act(() => root.render(<Library currentDocId={null} onSelect={() => {}} />));
      expect(item()).toBeNull();
    } finally {
      move.mockReset();
    }
  });

  it("then only asks again for the books audio is being made for", () => {
    vi.useFakeTimers();
    documents = [testDoc({ id: "doc-a" }), testDoc({ id: "doc-b", background_synthesis: true })];
    synthesisProgress = {};
    act(() => root.render(<Library currentDocId={null} onSelect={() => {}} />));
    refreshSynthesisProgress.mockClear();
    act(() => void vi.advanceTimersByTime(10_500));
    expect(refreshSynthesisProgress.mock.calls).toEqual([["doc-b"]]);
    vi.useRealTimers();
  });

  it("keeps what is above the books when none match", () => {
    documents = [];
    act(() => root.render(<Library currentDocId={null} onSelect={() => {}} header={<p>above</p>} emptyMessage="none" />));
    expect(container.textContent).toBe("abovenone");
  });
});
