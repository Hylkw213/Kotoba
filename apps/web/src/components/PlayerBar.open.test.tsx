import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlayerBar, makingAudioLabel } from "./PlayerBar";
import { ShellActionsContext } from "../shellActions";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import { useSetupStore } from "../store/setup";
import { useModelsStore } from "../store/models";
import { useRecordingsStore } from "../store/recordings";

const player = {
  isReady: true,
  toggle: vi.fn(),
  pause: vi.fn(),
  recenter: vi.fn(),
  setVolume: vi.fn(),
  setSpeed: vi.fn(),
  seekRelativeSentence: vi.fn(),
  skip: vi.fn(),
  toggleBookmarkHere: vi.fn(),
  seekToSentence: vi.fn(),
  prevChapter: vi.fn(),
  nextChapter: vi.fn(),
  isBlockSkipped: () => false,
  getBufferedChunkIds: () => [] as string[],
  retryFailed: vi.fn(),
};
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player, usePlayerOptional: () => player }));

describe("PlayerBar onOpenReader", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    useReaderStore.setState({
      currentDocId: "d1",
      currentDoc: { id: "d1", title: "My Book", has_cover: false, speed: 1, total_words: 100, status: "ready" } as never,
      text: { chapters: [{ id: "c1", title: "Chapter One" }] } as never,
      currentChapterId: "c1",
      chunks: [{ id: "k1", sentence_ids: ["s1"] }] as never,
      engines: [],
    });
    useAudioStore.setState({ playbackState: "paused", volume: 0.6, positionOffsetS: 0, currentChunkId: null });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    useReaderStore.setState({ generation: null, synthesisProgress: {} });
    useAudioStore.setState({ readiness: {} });
    act(() => root.unmount());
    container.remove();
  });

  it("makes the cover/title block a button that calls the handler", () => {
    const onOpen = vi.fn();
    act(() => root.render(<PlayerBar showRecenter={false} onOpenReader={onOpen} />));
    const btn = container.querySelector<HTMLButtonElement>('button[aria-label="Open in reader"]')!;
    expect(btn).not.toBeNull();
    expect(btn.textContent).toContain("Chapter One");
    act(() => btn.click());
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(player.toggle).not.toHaveBeenCalled();
  });

  it("renders no such button without the prop", () => {
    act(() => root.render(<PlayerBar />));
    expect(container.querySelector('button[aria-label="Open in reader"]')).toBeNull();
    expect(container.querySelector("div.player-bar-now")).not.toBeNull();
  });

  it("shows the book title and chapter title as two lines in the left block", () => {
    act(() => root.render(<PlayerBar showRecenter={false} />));
    expect(container.querySelector(".player-bar-title")!.textContent).toBe("My Book");
    expect(container.querySelector(".player-bar-sub")!.textContent).toBe("Chapter One");
  });

  it("collects the secondary controls under one More button", () => {
    act(() => root.render(<PlayerBar showRecenter={true} />));
    expect(container.querySelector('button[aria-label="Export audiobook"]')).toBeNull();
    const more = container.querySelector<HTMLButtonElement>('button[aria-label="More playback options"]')!;
    expect(more.getAttribute("aria-expanded")).toBe("false");
    act(() => more.click());
    expect(more.getAttribute("aria-expanded")).toBe("true");
    const items = Array.from(container.querySelectorAll('[role="menuitem"]')).map((e) => e.textContent);
    expect(items.join("|")).toContain("Voice");
    expect(items.join("|")).toContain("Playback settings");
    expect(items.join("|")).toContain("Scroll to current sentence");
    expect(items.join("|")).toContain("Export audiobook");
    const scroll = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).find((e) =>
      e.textContent?.includes("Scroll to current"),
    )!;
    act(() => scroll.click());
    expect(player.recenter).toHaveBeenCalledTimes(1);
    expect(container.querySelector('[role="menu"]')).toBeNull();
  });

  it("omits Scroll to current sentence when showRecenter is false and opens skip toggles", () => {
    act(() => root.render(<PlayerBar showRecenter={false} />));
    act(() => container.querySelector<HTMLButtonElement>('button[aria-label="More playback options"]')!.click());
    expect(container.textContent).not.toContain("Scroll to current sentence");
    const settings = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')).find((e) =>
      e.textContent?.includes("Playback settings"),
    )!;
    act(() => settings.click());
    expect(container.querySelectorAll(".player-bar-skip-toggle input").length).toBe(5);
  });

  it("replaces the play glyph with a spinner while buffering", () => {
    useAudioStore.setState({ playbackState: "buffering" });
    act(() => root.render(<PlayerBar />));
    const toggle = container.querySelector<HTMLButtonElement>(".player-bar-toggle")!;
    expect(toggle.querySelector(".pb-spinner")).not.toBeNull();
    expect(toggle.getAttribute("aria-busy")).toBe("true");
  });

  it("says that the book's voice waits for the graphics card", () => {
    useReaderStore.setState({ currentDoc: { ...useReaderStore.getState().currentDoc!, engine_id: "voxcpm", voice_id: "v" } as never });
    useModelsStore.setState({ models: [{ id: "voxcpm", display_name: "VoxCPM2", state: "unavailable", unavailable: "card_later", languages: [] }] as never });
    useAudioStore.setState({ playbackState: "buffering" });
    act(() => root.render(<PlayerBar />));
    expect(container.querySelector(".player-bar-status")!.textContent).toBe("VoxCPM2 waits for your graphics card");
    act(() => useModelsStore.setState({ models: [] }));
  });

  it("says that the voice is still downloading to who presses play, also when the book is opened after the bar", () => {
    const { currentDoc } = useReaderStore.getState();
    useReaderStore.setState({ currentDoc: null });
    act(() => root.render(<PlayerBar />));
    act(() => useReaderStore.setState({ currentDoc }));
    act(() => useSetupStore.setState({ status: { phase: "progress", stage: "voice", fraction: 0.456 } }));
    expect(container.querySelector(".player-bar-status")).toBeNull();
    act(() => useAudioStore.setState({ playbackState: "buffering" }));
    expect(container.querySelector(".player-bar-status")!.textContent).toBe("The voice is still downloading, 45%");
    act(() => useSetupStore.setState({ status: { phase: "ready" } }));
    expect(container.querySelector(".player-bar-status")).toBeNull();
  });

  it("flags a book whose language its voice doesn't speak, and opens the voice picker", () => {
    useReaderStore.setState({
      currentDoc: {
        id: "d1", title: "Libro", has_cover: false, speed: 1, total_words: 100, status: "ready",
        engine_id: "kokoro", voice_id: "af_heart", language: "es",
      } as never,
      engines: [
        {
          id: "kokoro", display_name: "Kokoro", availability: "ready",
          voices: [
            { id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" },
            { id: "ef_dora", name: "Dora", language: "es", language_label: "Spanish" },
          ],
        },
      ] as never,
    });
    act(() => root.render(<PlayerBar />));
    const status = container.querySelector(".player-bar-status")!;
    expect(status.textContent).toContain("Book is in Spanish");
    act(() => status.querySelector<HTMLButtonElement>("button")!.click());
    expect(document.querySelector(".voice-panel .voice-picker-language-note")).not.toBeNull();
    act(() => document.querySelector<HTMLButtonElement>(".voice-panel .modal-close")!.click());
    expect(document.querySelector(".voice-panel")).toBeNull();

    // Matching voice: no line.
    act(() => useReaderStore.setState({ currentDoc: { ...useReaderStore.getState().currentDoc!, voice_id: "ef_dora" } }));
    expect(container.querySelector(".player-bar-status")).toBeNull();

    // A Dutch book: no engine has a Dutch voice. Say it isn't supported,
    // with no button (nothing to switch to).
    act(() =>
      useReaderStore.setState({
        currentDoc: { ...useReaderStore.getState().currentDoc!, voice_id: "af_heart", language: "nl" } as never,
      }),
    );
    const unsupported = container.querySelector(".player-bar-status")!;
    expect(unsupported.textContent).toBe("Dutch isn't supported yet");
    expect(unsupported.getAttribute("title")).toBe(
      "No voice speaks Dutch yet, so this book is read with American English pronunciation",
    );
    expect(unsupported.querySelector("button")).toBeNull();

    // A model that speaks Dutch but can't run on this computer doesn't
    // count: still unsupported, no "turn it on" hint. One that is merely
    // off gets the hint.
    const vox = {
      id: "voxcpm", display_name: "VoxCPM2", optional: true, enabled: false, downloaded: false,
      state: "unavailable", unavailable: "needs_gpu", languages: ["nl"],
    };
    act(() => useModelsStore.setState({ models: [vox] as never }));
    expect(container.querySelector(".player-bar-status")!.textContent).toBe("Dutch isn't supported yet");
    act(() => useModelsStore.setState({ models: [{ ...vox, state: "off", unavailable: null }] as never }));
    expect(container.querySelector(".player-bar-status")!.textContent).toBe(
      "Dutch: prepare it with VoxCPM2",
    );
    act(() => useModelsStore.setState({ models: [] }));
  });

  it("shows the voice, opens the panel with one click and gives the focus back on close", () => {
    const voices = [{ id: "af_heart", name: "Heart" }, { id: "af_bella", name: "Bella" }];
    useReaderStore.setState({
      engines: [{ id: "kokoro", display_name: "Kokoro", availability: "ready", coresident: true, voices }] as never,
      currentDoc: { ...useReaderStore.getState().currentDoc!, engine_id: "kokoro", voice_id: "af_heart" } as never,
    });
    act(() => root.render(<PlayerBar />));
    const button = container.querySelector<HTMLButtonElement>(".player-bar-voice")!;
    expect(button.textContent).toBe("Heart");
    expect(button.getAttribute("aria-label")).toBe("Voice: Kokoro \u00b7 Heart");
    act(() => button.click());
    const panel = document.querySelector<HTMLElement>("section.voice-panel")!;
    expect(panel.getAttribute("aria-label")).toBe("Voice");
    expect(button.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(panel);
    expect(document.querySelector(".modal-overlay")).toBeNull();
    // Not a modal: the playback shortcuts stay on.
    expect(document.body.hasAttribute("data-modal-open")).toBe(false);

    act(() => useReaderStore.setState({ currentDoc: { ...useReaderStore.getState().currentDoc!, voice_id: "af_bella" } }));
    expect(button.textContent).toBe("Bella");

    act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(document.querySelector(".voice-panel")).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it("shows a Retry button in the status line when the current chunk failed", () => {
    useAudioStore.setState({
      playbackState: "buffering",
      currentChunkId: "k1",
      readiness: { k1: "failed" } as never,
    });
    act(() => root.render(<PlayerBar />));
    const retry = container.querySelector<HTMLButtonElement>(".player-bar-retry")!;
    expect(container.querySelector(".player-bar-status")!.textContent).toContain("Synthesis failed");
    act(() => retry.click());
    expect(player.retryFailed).toHaveBeenCalledTimes(1);
  });

  it("shows the making-audio line from generation data and opens the generation panel", () => {
    const openQueue = vi.fn();
    useReaderStore.setState({
      generation: {
        items: [{ doc_id: "d1", state: "generating", total: 10, ready: 3, fraction: 0.3 }],
        playing_item: null,
      } as never,
      synthesisProgress: {
        d1: { per_chapter: [{ chapter_id: "c1", total: 4, ready: 4 }, { chapter_id: "c2", total: 6, ready: 0 }] },
      } as never,
      refreshGeneration: vi.fn(async () => {}),
      refreshSynthesisProgress: vi.fn(async () => {}),
    });
    act(() =>
      root.render(
        <ShellActionsContext.Provider value={{ openQueue }}>
          <PlayerBar />
        </ShellActionsContext.Provider>,
      ),
    );
    const line = container.querySelector<HTMLButtonElement>(".player-bar-making")!;
    expect(line.textContent).toBe("Preparing \u00b7 1 of 2 chapters");
    act(() => line.click());
    expect(openQueue).toHaveBeenCalledTimes(1);
  });

  describe("long-buffering status line", () => {
    const twoChunks = [
      { id: "k1", index: 0, block_id: "b1", sentence_ids: ["s1"] },
      { id: "k2", index: 1, block_id: "b1", sentence_ids: ["s2"] },
    ] as never;

    function bufferLong(readiness: Record<string, string>, buffered: string[]) {
      vi.useFakeTimers();
      player.getBufferedChunkIds = () => buffered;
      useReaderStore.setState({ chunks: twoChunks, text: { chapters: [{ id: "c1", title: "Chapter One" }], blocks: [] } as never });
      useAudioStore.setState({ playbackState: "buffering", currentChunkId: "k1", readiness: readiness as never });
      act(() => root.render(<PlayerBar />));
      act(() => {
        vi.advanceTimersByTime(21_000);
      });
    }

    afterEach(() => {
      vi.useRealTimers();
      player.getBufferedChunkIds = () => [];
    });

    it("says it is waiting for audio (not 'ready') when only the already-played chunk is ready", () => {
      bufferLong({ k1: "ready" }, ["k1"]);
      const text = container.querySelector(".player-bar-status")?.textContent ?? "";
      expect(text).not.toContain("Stalled");
      expect(text).toContain("Waiting for audio to be made");
    });

    it("says that Kotoba listens when an audiobook isn't heard that far yet", () => {
      const before = useReaderStore.getState().currentDoc!;
      useReaderStore.setState({ currentDocId: before.id, currentDoc: { ...before, engine_id: "recording", voice_id: "rec-1" } });
      useRecordingsStore.setState({ byDoc: { [before.id]: { voice_id: "rec-1", status: "listening" } as never } });
      bufferLong({ k1: "ready" }, ["k1"]);
      const text = container.querySelector(".player-bar-status")?.textContent ?? "";
      expect(text).toContain("hasn\u2019t listened to this part yet");
      useRecordingsStore.setState({ byDoc: {} });
    });

    it("says the disk is full instead of waiting without a word (#243)", () => {
      useReaderStore.setState({
        generation: {
          items: [], paused: false, vram_pressure: false, downloads_paused: false,
          active_doc_id: null, playing_doc_id: "d1", playing_item: null,
          rate_chunks_per_s: null, remaining_total: 0, eta_s: null,
          disk_full: { message: "The disk is full: free some space for Kotoba to go on preparing audio (2 MB free).", free_bytes: 2097152 },
        } as never,
      });
      bufferLong({ k1: "ready" }, ["k1"]);
      const text = container.querySelector(".player-bar-status")?.textContent ?? "";
      expect(text).toContain("The disk is full");
      expect(text).not.toContain("Waiting for audio to be made");
    });

    it("names the missing drive, unless it is another book's", () => {
      const away = (doc_ids: string[]) =>
        useReaderStore.setState({
          generation: {
            items: [], paused: false, vram_pressure: false, downloads_paused: false,
            active_doc_id: null, playing_doc_id: "d1", playing_item: null,
            rate_chunks_per_s: null, remaining_total: 0, eta_s: null,
            disk_full: { kind: "not_writable", message: "hdd isn't connected.", free_bytes: null, away: Object.fromEntries(doc_ids.map((d) => [d, `hdd of ${d} isn't connected.`])) },
          } as never,
        });
      away(["d1"]);
      bufferLong({ k1: "ready" }, ["k1"]);
      const status = () => container.querySelector(".player-bar-status")?.textContent ?? "";
      expect(status()).toContain("hdd of d1 isn't connected");
      act(() => away(["other"]));
      expect(status()).not.toContain("isn't connected");
    });

    it("still says stalled when the next chunk is ready but never made it into the buffer", () => {
      bufferLong({ k1: "ready", k2: "ready" }, ["k1"]);
      expect(container.querySelector(".player-bar-status")?.textContent).toContain("Stalled");
    });
  });

  it("makingAudioLabel falls back to a percentage without per-chapter data", () => {
    expect(makingAudioLabel({ fraction: 0.456 } as never, undefined)).toBe("Preparing \u00b7 46%");
  });
});

describe("PlayerBar while a document is opening", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    useReaderStore.setState({
      currentDocId: "d9",
      currentDoc: null,
      text: null,
      chunks: [],
      extraction: null,
      documents: [{ id: "d9", title: "Opening Book", has_cover: false, status: "ready" }] as never,
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    useReaderStore.setState({ currentDocId: null, documents: [], extraction: null });
    act(() => root.unmount());
    container.remove();
  });

  it("shows the opening book's title and a skeleton instead of 'Nothing playing'", () => {
    act(() => root.render(<PlayerBar />));
    expect(container.querySelector(".player-bar-title")!.textContent).toBe("Opening Book");
    expect(container.textContent).not.toContain("Nothing playing");
    expect(container.querySelector(".player-bar-sub-skeleton.skeleton")).not.toBeNull();
    expect(container.querySelector('[role="status"]')!.textContent).toBe("Loading Opening Book\u2026");
    expect(container.querySelector(".player-bar")!.getAttribute("aria-busy")).toBe("true");
    expect(container.querySelector<HTMLButtonElement>('button[aria-label="Play"]')!.disabled).toBe(true);
    expect(container.querySelector<HTMLButtonElement>('button[aria-label="Next chapter"]')!.disabled).toBe(true);
    expect(container.querySelector(".player-bar-time-elapsed")!.textContent).toBe("--:--");
  });

  it("names the extraction stage while the text is being prepared", () => {
    useReaderStore.setState({
      documents: [{ id: "d9", title: "Opening Book", has_cover: false, status: "extracting" }] as never,
      extraction: { stage: "extract", pct: 42 },
    });
    act(() => root.render(<PlayerBar />));
    expect(container.querySelector(".player-bar-sub")!.textContent).toBe("Preparing text\u2026 42%");
  });

  it("only says 'Nothing playing' with no document at all", () => {
    useReaderStore.setState({ currentDocId: null, documents: [] });
    act(() => root.render(<PlayerBar />));
    expect(container.querySelector(".player-bar-title")!.textContent).toBe("Nothing playing");
  });
});
