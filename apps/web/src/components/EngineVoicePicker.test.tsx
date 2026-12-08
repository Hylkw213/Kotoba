import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Engine } from "../api/types";
import { EngineVoicePicker, groupVoicesByLanguage, listedVoices, matchesQuery, orderLanguageLabels } from "./EngineVoicePicker";

// `vi.hoisted` so `state` is initialized before the (hoisted) `vi.mock`
// factory below runs, and mutable so individual tests/describe blocks can
// swap in a different `engines`/`currentDoc` fixture without re-mocking.
type Doc = {
  engine_id: string;
  voice_id: string;
  language?: string | null;
  audio_mode?: "stream" | "save" | "full";
  prepared_at?: string | null;
};
const state = vi.hoisted(() => ({
  engines: [] as Engine[],
  currentDoc: null as Doc | null,
  loadEngines: vi.fn(),
}));

vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof state) => unknown) => selector(state),
}));

const apiMock = vi.hoisted(() => ({ installVoice: vi.fn() }));
vi.mock("../api/client", () => ({
  enginePreviewUrl: (e: string, v: string) => `/preview/${e}/${v}`,
  installVoice: apiMock.installVoice,
}));
// Mutable (like `state` above) so the "no PlayerProvider ancestor" test
// below can swap in `null` -- mirrors what `usePlayerOptional()` actually
// returns outside a `PlayerProvider` (e.g. `EngineVoicePicker` embedded in
// `SettingsDialog`, mounted from `App.tsx` rather than `Reader.tsx`).
const playerState = vi.hoisted(() => ({
  player: { setEngineVoice: vi.fn() } as { setEngineVoice: (engineId: string, voiceId: string) => Promise<void> } | null,
}));

vi.mock("../player/PlayerContext", () => ({
  usePlayerOptional: () => playerState.player,
}));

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

/** A Kokoro-shaped engine spanning three `language_label`s, mirroring the
 * real catalog after the language-grouping change: 2 American English
 * voices, 1 British English voice, 1 Spanish voice. */
function multiLangEngine(): Engine {
  return {
    ...testEngine(),
    voices: [
      { id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" },
      { id: "af_bella", name: "Bella", language: "en-US", language_label: "American English" },
      { id: "bf_alice", name: "Alice", language: "en-GB", language_label: "British English" },
      { id: "ef_dora", name: "Dora", language: "es", language_label: "Spanish" },
    ],
  };
}

/** Fake standing in for the browser's `Audio`/`HTMLAudioElement` — jsdom
 * doesn't implement real media playback (`.play()` throws/no-ops), so
 * `EngineVoicePicker` gets a controllable double instead. */
class FakeAudio {
  static instances: FakeAudio[] = [];
  src = "";
  pause = vi.fn();
  play = vi.fn().mockResolvedValue(undefined);
  addEventListener = vi.fn();
  constructor() {
    FakeAudio.instances.push(this);
  }
}

describe("EngineVoicePicker unmount cleanup", () => {
  let root: Root;
  let container: HTMLDivElement;
  let originalAudio: unknown;

  beforeEach(() => {
    state.engines = [testEngine()];
    state.currentDoc = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    FakeAudio.instances = [];
    originalAudio = (globalThis as unknown as { Audio?: unknown }).Audio;
    (globalThis as unknown as { Audio: unknown }).Audio = FakeAudio;
  });

  afterEach(() => {
    root.unmount();
    container.remove();
    (globalThis as unknown as { Audio: unknown }).Audio = originalAudio;
  });

  it("pauses and clears the preview <audio> element on unmount", async () => {
    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });

    const previewButton = container.querySelector(".voice-row-preview") as HTMLButtonElement;
    expect(previewButton).toBeTruthy();
    await act(async () => {
      previewButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    const audio = FakeAudio.instances[0];
    expect(audio).toBeTruthy();
    expect(audio.play).toHaveBeenCalled();

    await act(async () => {
      root.unmount();
    });

    expect(audio.pause).toHaveBeenCalled();
    expect(audio.src).toBe("");
  });
});

describe("EngineVoicePicker Escape handling", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    state.engines = [testEngine()];
    state.currentDoc = null;
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    container.remove();
    document.body.removeAttribute("data-modal-open");
  });

  it("closes on Escape and marks/unmarks document.body as having an open modal", async () => {
    const onClose = vi.fn();
    await act(async () => {
      root.render(<EngineVoicePicker onClose={onClose} />);
    });

    expect(document.body.getAttribute("data-modal-open")).toBe("true");

    await act(async () => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    expect(onClose).toHaveBeenCalledTimes(1);

    await act(async () => {
      root.unmount();
    });
    expect(document.body.hasAttribute("data-modal-open")).toBe(false);
  });
});

describe("groupVoicesByLanguage", () => {
  it("groups voices by language_label, preserving each group's order", () => {
    const groups = groupVoicesByLanguage(multiLangEngine().voices);
    expect(Array.from(groups.keys())).toEqual(["American English", "British English", "Spanish"]);
    expect(groups.get("American English")?.map((v) => v.id)).toEqual(["af_heart", "af_bella"]);
    expect(groups.get("British English")?.map((v) => v.id)).toEqual(["bf_alice"]);
  });

  it("defaults a voice with no language_label to 'English'", () => {
    const groups = groupVoicesByLanguage([{ id: "v1", name: "One" }]);
    expect(Array.from(groups.keys())).toEqual(["English"]);
  });
});

describe("orderLanguageLabels", () => {
  it("puts American English first, then British English, then alphabetical, with no current language", () => {
    const labels = ["Spanish", "British English", "American English", "French"];
    expect(orderLanguageLabels(labels, null)).toEqual([
      "American English",
      "British English",
      "French",
      "Spanish",
    ]);
  });

  it("puts the current voice's language first, ahead of American/British English", () => {
    const labels = ["Spanish", "British English", "American English"];
    expect(orderLanguageLabels(labels, "Spanish")).toEqual(["Spanish", "American English", "British English"]);
  });
});

function click(el: Element | null | undefined): Promise<void> {
  return act(async () => {
    (el as HTMLElement).dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    await Promise.resolve();
  });
}

function names(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll(".voice-row-name")).map((n) => n.textContent ?? "");
}

function chips(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll(".voice-picker-chip")).map(
    (c) => c.firstChild?.textContent ?? "",
  );
}

function pressedChip(container: HTMLElement): string | null {
  return container.querySelector('.voice-picker-chip[aria-pressed="true"]')?.firstChild?.textContent ?? null;
}

describe("EngineVoicePicker language chips", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    root.unmount();
    container.remove();
    document.body.removeAttribute("data-modal-open");
  });

  it("shows one chip per language, the current voice's first and selected, and its voices only", async () => {
    state.engines = [multiLangEngine()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "bf_alice" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });

    expect(chips(container)).toEqual(["British English", "American English", "Spanish"]);
    expect(pressedChip(container)).toBe("British English");
    expect(names(container)).toEqual(["Alice"]);
    expect(container.querySelector(".voice-row.selected .voice-row-name")?.textContent).toBe("Alice");

    await click(Array.from(container.querySelectorAll(".voice-picker-chip"))[1]);
    expect(pressedChip(container)).toBe("American English");
    expect(names(container)).toEqual(["Heart", "Bella"]);
  });

  it("lists a single-language engine's voices with no chips", async () => {
    state.engines = [testEngine()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });

    expect(container.querySelectorAll(".voice-picker-chip").length).toBe(0);
    expect(names(container)).toEqual(["Heart"]);
  });

  it("puts a Spanish book's language first and selected, with a note, when its voice is English", async () => {
    state.engines = [multiLangEngine()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart", language: "es" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });

    expect(container.querySelector(".voice-picker-language-note")?.textContent).toBe(
      "This book is in Spanish, but the current voice speaks American English.",
    );
    expect(chips(container)).toEqual(["Spanish", "American English", "British English"]);
    expect(pressedChip(container)).toBe("Spanish");
    expect(names(container)).toEqual(["Dora"]);
  });

  it("says to download one when no voice of the book's language is installed", async () => {
    const engine = { ...multiLangEngine(), supports_voice_management: true };
    engine.voices = engine.voices.map((v) => (v.id === "ef_dora" ? { ...v, installed: false } : v));
    state.engines = [engine];
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart", language: "es" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });

    expect(container.querySelector(".voice-picker-language-note")?.textContent).toContain(
      "No Spanish voice is installed yet: download one below.",
    );
    // ...and it is right there, with its Download button.
    expect(pressedChip(container)).toBe("Spanish");
    expect(container.querySelector('[aria-label="Download Dora"]')).toBeTruthy();
  });

  it("says plainly when no voice speaks the book's language at all", async () => {
    state.engines = [multiLangEngine()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart", language: "nl" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });

    expect(container.querySelector(".voice-picker-language-note")?.textContent).toBe(
      "This book is in Dutch, but the current voice speaks American English. " +
        "No voice speaks Dutch yet, so it is read with American English pronunciation.",
    );
  });

  it("shows no note when the voice already speaks the book's language (any variant)", async () => {
    state.engines = [multiLangEngine()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "bf_alice", language: "en-US" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });

    expect(container.querySelector(".voice-picker-language-note")).toBeNull();
  });
});

describe("EngineVoicePicker onSelect/selected (choose-default mode)", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    state.engines = [testEngine()];
    state.currentDoc = null; // no open document in this mode
    playerState.player = { setEngineVoice: vi.fn() };
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    root.unmount();
    container.remove();
    document.body.removeAttribute("data-modal-open");
  });

  it("regression: renders and selects without throwing when there is no PlayerProvider ancestor", async () => {
    // Reproduces a real crash: `SettingsDialog` (mounted from `App.tsx`,
    // outside `PlayerProvider`, which only wraps `Reader.tsx`) embeds this
    // picker in "choose default" mode. `usePlayerOptional()` returns `null`
    // there -- the component must not touch `player` at all in that case,
    // only call `onSelect`.
    playerState.player = null;
    const onSelect = vi.fn();
    const onClose = vi.fn();

    // If `EngineVoicePicker` still called the (now-optional) player hook
    // unconditionally, this render would throw "usePlayer must be used
    // within a PlayerProvider" and unmount the whole tree -- reaching the
    // assertions below at all is the regression check.
    await act(async () => {
      root.render(
        <EngineVoicePicker onClose={onClose} onSelect={onSelect} selected={{ engineId: "kokoro", voiceId: "af_heart" }} />,
      );
    });

    const selectButton = container.querySelector(".voice-row-select") as HTMLButtonElement;
    await act(async () => {
      selectButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(onSelect).toHaveBeenCalledWith("kokoro", "af_heart");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("marks `selected` as current instead of currentDoc, and calls onSelect (not the player) on pick", async () => {
    const onSelect = vi.fn();
    const onClose = vi.fn();
    await act(async () => {
      root.render(
        <EngineVoicePicker onClose={onClose} onSelect={onSelect} selected={{ engineId: "kokoro", voiceId: "af_heart" }} />,
      );
    });

    // The voice is marked current even though `currentDoc` is null.
    expect(container.querySelector(".voice-row.selected .voice-row-name")?.textContent).toBe("Heart");

    const selectButton = container.querySelector(".voice-row-select") as HTMLButtonElement;
    await act(async () => {
      selectButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });

    expect(onSelect).toHaveBeenCalledWith("kokoro", "af_heart");
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("EngineVoicePicker downloads, search and downloaded books", () => {
  let root: Root;
  let container: HTMLDivElement;

  function managed(): Engine {
    return {
      ...testEngine(),
      supports_voice_management: true,
      voices: [
        { id: "af_heart", name: "Heart", installed: true },
        { id: "af_bella", name: "Bella", installed: false },
        { id: "af_sky", name: "Sky", installed: true },
        { id: "af_blend_1", name: "Mix", installed: true, blend: [{ voice: "af_heart", weight: 1 }] },
      ],
    };
  }

  beforeEach(() => {
    state.engines = [managed()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart", audio_mode: "save" };
    playerState.player = { setEngineVoice: vi.fn().mockResolvedValue(undefined) };
    apiMock.installVoice.mockReset().mockResolvedValue({});
    state.loadEngines.mockReset().mockResolvedValue(undefined);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    root.unmount();
    container.remove();
    document.body.removeAttribute("data-modal-open");
  });

  async function open(onClose = () => {}): Promise<void> {
    await act(async () => {
      root.render(<EngineVoicePicker onClose={onClose} />);
    });
  }

  it("lists not-downloaded voices after the downloaded ones, with a Download button, blends in their own chip", async () => {
    await open();
    expect(chips(container)).toEqual(["English", "Blends"]);
    expect(names(container)).toEqual(["Heart", "Sky", "Bella"]);
    expect(container.querySelectorAll(".voice-row-download").length).toBe(1);
    expect(container.querySelector(".voice-row.not-installed .voice-row-name")?.textContent).toBe("Bella");
    await click(Array.from(container.querySelectorAll(".voice-picker-chip"))[1]);
    expect(names(container)).toEqual(["Mix"]);
  });

  it("hides not-downloaded voices when the engine can't download them", async () => {
    state.engines = [{ ...managed(), supports_voice_management: false }];
    await open();
    expect(names(container)).toEqual(["Heart", "Sky"]);
    expect(container.textContent).not.toContain("Manage voices…");
  });

  it("downloads a voice and then switches the book to it", async () => {
    const onClose = vi.fn();
    await open(onClose);
    await click(container.querySelector('[aria-label="Download Bella"]'));
    await act(async () => {
      await Promise.resolve();
    });
    expect(apiMock.installVoice).toHaveBeenCalledWith("kokoro", "af_bella");
    expect(state.loadEngines).toHaveBeenCalled();
    expect(playerState.player!.setEngineVoice).toHaveBeenCalledWith("kokoro", "af_bella");
    expect(onClose).toHaveBeenCalled();
  });

  it("shows a failed download inline and does not switch", async () => {
    apiMock.installVoice.mockRejectedValue(new Error("no network"));
    await open();
    await click(container.querySelector('[aria-label="Download Bella"]'));
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("no network");
    expect(playerState.player!.setEngineVoice).not.toHaveBeenCalled();
  });

  it("searches every language at once", async () => {
    state.engines = [
      {
        ...multiLangEngine(),
        voices: [
          ...multiLangEngine().voices,
          { id: "am_adam", name: "Adam", language: "en-US", language_label: "American English" },
          { id: "am_eric", name: "Eric", language: "en-US", language_label: "American English" },
          { id: "bm_dan", name: "Daniel", language: "en-GB", language_label: "British English" },
        ],
      },
    ];
    await open();
    const search = container.querySelector(".voice-picker-search") as HTMLInputElement;
    await act(async () => {
      const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
      set.call(search, "da");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(container.querySelectorAll(".voice-picker-chip").length).toBe(0);
    expect(names(container)).toEqual(["Adam", "Daniel"]);
    expect(Array.from(container.querySelectorAll(".voice-picker-section-name")).map((n) => n.textContent)).toEqual([
      "American English",
      "British English",
    ]);
  });

  it("asks before switching a downloaded book, and switches only on confirm", async () => {
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart", audio_mode: "full", prepared_at: "then" };
    const onClose = vi.fn();
    await open(onClose);
    await click(Array.from(container.querySelectorAll(".voice-row-select")).find((b) => b.textContent?.includes("Sky")));
    expect(playerState.player!.setEngineVoice).not.toHaveBeenCalled();
    const box = container.querySelector(".voice-picker-confirm");
    expect(box?.textContent).toContain("This book is downloaded in Heart. Switching downloads it again in Sky");
    expect(box?.textContent).toContain("the Heart audio is removed once that's complete");

    await click(Array.from(box!.querySelectorAll("button")).find((b) => b.textContent === "Cancel"));
    expect(container.querySelector(".voice-picker-confirm")).toBeNull();
    expect(playerState.player!.setEngineVoice).not.toHaveBeenCalled();

    await click(Array.from(container.querySelectorAll(".voice-row-select")).find((b) => b.textContent?.includes("Sky")));
    await click(container.querySelector(".voice-picker-confirm .settings-save"));
    expect(playerState.player!.setEngineVoice).toHaveBeenCalledWith("kokoro", "af_sky");
    expect(onClose).toHaveBeenCalled();
  });

  it("says 'being downloaded' while the download is still running", async () => {
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart", audio_mode: "full", prepared_at: null };
    await open();
    await click(Array.from(container.querySelectorAll(".voice-row-select")).find((b) => b.textContent?.includes("Sky")));
    expect(container.querySelector(".voice-picker-confirm")?.textContent).toContain("This book is being downloaded in Heart");
  });

  it("never asks in choose-default mode, even with a downloaded book open", async () => {
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart", audio_mode: "full", prepared_at: "then" };
    const onSelect = vi.fn();
    await act(async () => {
      root.render(
        <EngineVoicePicker onClose={() => {}} onSelect={onSelect} selected={{ engineId: "kokoro", voiceId: "af_heart" }} />,
      );
    });
    await click(Array.from(container.querySelectorAll(".voice-row-select")).find((b) => b.textContent?.includes("Sky")));
    expect(container.querySelector(".voice-picker-confirm")).toBeNull();
    expect(onSelect).toHaveBeenCalledWith("kokoro", "af_sky");
  });
});

describe("listedVoices / matchesQuery", () => {
  it("keeps the current voice even when the engine can't download and it isn't installed", () => {
    const e = { ...testEngine(), voices: [{ id: "a", name: "A" }, { id: "b", name: "B", installed: false }] };
    expect(listedVoices(e, "b").map((v) => v.id)).toEqual(["a", "b"]);
    expect(listedVoices(e, "a").map((v) => v.id)).toEqual(["a"]);
  });

  it("matches name, description and language label, case-insensitively", () => {
    const v = { id: "bf_alice", name: "Alice", description: "warm", language_label: "British English" };
    expect(matchesQuery(v, "ALI")).toBe(true);
    expect(matchesQuery(v, "warm")).toBe(true);
    expect(matchesQuery(v, "british")).toBe(true);
    expect(matchesQuery(v, "spanish")).toBe(false);
  });
});
