import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Engine } from "../api/types";
import { EngineVoicePicker, groupVoicesByLanguage, orderLanguageLabels } from "./EngineVoicePicker";

// `vi.hoisted` so `state` is initialized before the (hoisted) `vi.mock`
// factory below runs, and mutable so individual tests/describe blocks can
// swap in a different `engines`/`currentDoc` fixture without re-mocking.
const state = vi.hoisted(() => ({
  engines: [] as Engine[],
  currentDoc: null as { engine_id: string; voice_id: string } | null,
}));

vi.mock("../store/reader", () => ({
  useReaderStore: (
    selector: (s: { engines: Engine[]; currentDoc: { engine_id: string; voice_id: string } | null }) => unknown,
  ) => selector(state),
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
    voice_kind: "preset",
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

    // Expand the engine card, then click the voice's preview button.
    const expandButton = container.querySelector(".engine-card-header") as HTMLButtonElement;
    await act(async () => {
      expandButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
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

describe("EngineVoicePicker language sections", () => {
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

  it("groups a multi-language engine's voices into sections, expanding only the current voice's language", async () => {
    state.engines = [multiLangEngine()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "bf_alice" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });
    // The engine card starts expanded already — it's the current
    // document's engine (see `expandedId`'s initial state).

    const headers = Array.from(container.querySelectorAll(".voice-language-header"));
    const labels = headers.map((h) => h.querySelector(".voice-language-name")?.textContent);
    // Current voice's language (British English) sorts first, then the
    // American-then-alphabetical rule for the rest.
    expect(labels).toEqual(["British English", "American English", "Spanish"]);

    const counts = headers.map((h) => h.querySelector(".voice-language-count")?.textContent);
    expect(counts).toEqual(["1 voice", "2 voices", "1 voice"]);

    // Only the British English section (containing bf_alice, the current
    // voice) is expanded by default.
    expect(container.querySelectorAll(".voice-language-voices").length).toBe(1);
    const openNames = Array.from(container.querySelectorAll(".voice-language-voices .voice-row-name")).map(
      (n) => n.textContent,
    );
    expect(openNames).toEqual(["Alice"]);
    expect(container.querySelector(".voice-row.selected .voice-row-name")?.textContent).toBe("Alice");

    // Clicking a different section's header expands it (accordion: only
    // one section open at a time).
    const americanHeader = headers.find(
      (h) => h.querySelector(".voice-language-name")?.textContent === "American English",
    ) as HTMLButtonElement;
    await act(async () => {
      americanHeader.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(container.querySelectorAll(".voice-language-voices").length).toBe(1);
    const openNamesAfter = Array.from(container.querySelectorAll(".voice-language-voices .voice-row-name")).map(
      (n) => n.textContent,
    );
    expect(openNamesAfter).toEqual(["Heart", "Bella"]);
  });

  it("renders a single-language engine's voices flat, with no language section headers", async () => {
    state.engines = [testEngine()];
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart" };

    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });
    // The engine card starts expanded already — it's the current
    // document's engine (see `expandedId`'s initial state).

    expect(container.querySelectorAll(".voice-language-header").length).toBe(0);
    expect(container.querySelector(".voice-row-name")?.textContent).toBe("Heart");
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

    // The engine card starts expanded (current engine) and the voice is
    // marked current even though `currentDoc` is null.
    expect(container.querySelector(".engine-card-current-badge")).toBeTruthy();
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

describe("EngineVoicePicker installed filtering", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    state.engines = [
      {
        ...testEngine(),
        supports_voice_management: true,
        voices: [
          { id: "af_heart", name: "Heart", installed: true },
          { id: "af_bella", name: "Bella", installed: false },
          { id: "af_sky", name: "Sky", installed: false },
          { id: "af_blend_1", name: "Mix", installed: true, blend: [{ voice: "af_heart", weight: 1 }] },
        ],
      },
    ];
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_heart" };
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    root.unmount();
    container.remove();
  });

  async function open(): Promise<string[]> {
    await act(async () => {
      root.render(<EngineVoicePicker onClose={() => {}} />);
    });
    const header = container.querySelector(".engine-card-header") as HTMLButtonElement;
    if (header.getAttribute("aria-expanded") !== "true") {
      await act(async () => {
        header.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      });
    }
    return Array.from(container.querySelectorAll(".voice-row-name")).map((n) => n.textContent ?? "");
  }

  it("lists only installed voices and blends", async () => {
    expect(await open()).toEqual(["Heart", "Mix"]);
  });

  it("keeps the selected voice visible even when not installed", async () => {
    state.currentDoc = { engine_id: "kokoro", voice_id: "af_sky" };
    expect(await open()).toEqual(["Heart", "Sky", "Mix"]);
  });

  it("offers Manage voices… only when the engine supports management", async () => {
    await open();
    expect(container.textContent).toContain("Manage voices…");
    await act(async () => root.render(<div />));
    state.engines = [{ ...state.engines[0], supports_voice_management: false }];
    await open();
    expect(container.textContent).not.toContain("Manage voices…");
  });
});
