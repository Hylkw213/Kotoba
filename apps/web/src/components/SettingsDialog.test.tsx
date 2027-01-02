import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Engine, EnginePool, GpuStatus, Settings } from "../api/types";
import { SettingsDialog } from "./SettingsDialog";

// Same `vi.hoisted` + mutable-fixture pattern `EngineVoicePicker.test.tsx`
// uses -- `SettingsDialog` embeds the real `EngineVoicePicker` (in its
// "choose" mode, via `onSelect`/`selected`), which itself reads
// `useReaderStore`/`usePlayer`, so both need mocking here too even though
// this file is only testing `SettingsDialog`'s own behavior.
const state = vi.hoisted(() => ({
  settings: null as Settings | null,
  engines: [] as Engine[],
  loadSettings: vi.fn(),
  saveSettings: vi.fn(),
  loadLibrary: vi.fn(async () => {}),
}));

vi.mock("../store/reader", () => ({
  useReaderStore: Object.assign((selector: (s: typeof state) => unknown) => selector(state), { setState: vi.fn() }),
}));
// `EngineVoicePicker` reads the player via `usePlayerOptional()` (returns
// `null` outside a `PlayerProvider`, rather than throwing like
// `usePlayer()`) precisely because this dialog is mounted with no
// `PlayerProvider` ancestor (it's opened from `App.tsx`'s sidebar, not
// from inside the reader) -- mocked away here the same way
// `EngineVoicePicker.test.tsx` does.
vi.mock("../player/PlayerContext", () => ({
  usePlayerOptional: () => null,
}));

// `SettingsDialog`'s GPU section polls `GET /api/gpu` (`api.getGpuStatus`)
// for the budget bar -- mocked here, leaving every other `api/client`
// export as the real (unused-by-these-tests) implementation, the same
// `importOriginal` pattern used so a mock added for one endpoint doesn't
// silently break `EngineVoicePicker`'s own (unmocked, in this file) calls.
const getGpuStatus = vi.fn<() => Promise<GpuStatus>>(async () => ({
  available: false,
  total_mb: null,
  used_mb: null,
  budget_mb: null,
  reserve_mb: 4096,
  others_mb: null,
  engines: {},
  pressure: false,
}));
const sse = vi.hoisted(() => ({
  handlers: {} as Record<string, (d: unknown) => void>,
}));
const getEnginePool = vi.fn<() => Promise<EnginePool>>();
const syncLibrary = vi.fn(async () => ({ imported: 2, skipped: 0, total: 2, errors: 0 }));
vi.mock("../api/sse", () => ({
  globalEventsUrl: () => "/api/events",
  subscribeToEvents: (
    _url: string,
    handlers: Record<string, (d: unknown) => void>,
  ) => {
    sse.handlers = handlers;
    return { close: () => undefined };
  },
}));
vi.mock("../api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/client")>();
  return {
    ...actual,
    getGpuStatus: () => getGpuStatus(),
    getEnginePool: () => getEnginePool(),
    syncLibrary: () => syncLibrary(),
    getLibraryTidy: async () => ({ enabled: true, confirmed: true, moves: [], pending: 0, pdf: 0, calibre: 0, uploads: 0, undoable: 0 }),
    getCollectionFolders: async () => ({ enabled: true, confirmed: true, moves: [], pending: 0, pdf: 0, calibre: 0, uploads: 0, undoable: 0 }),
    getStorageAudio: async () => ({
      total_bytes: 0,
      docs: [],
    }),
  };
});

// The stats pane's own behavior is covered by StatsTab.test.tsx.
vi.mock("./StatsTab", () => ({
  StatsTab: ({ onSelect }: { onSelect: (docId: string) => void }) => (
    <button
      type="button"
      data-testid="stats"
      onClick={() => onSelect("doc-1")}
    />
  ),
}));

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

function pool(over: Partial<EnginePool> = {}): EnginePool {
  return {
    desired: 1,
    running: 1,
    limit: 24,
    limit_setting: null,
    per_engine_mb: 1600,
    vram_free_mb: 9000,
    reserve_mb: 4096,
    auto_available: true,
    reason: "available",
    ...over,
  };
}

function kokoroEngine(): Engine {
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
    voices: [
      { id: "af_heart", name: "Heart" },
      { id: "af_bella", name: "Bella" },
    ],
  };
}

/** Clicks a category in the settings sidebar (only the selected category's
 * rows are in the DOM). */
async function selectCategory(label: string): Promise<void> {
  const tab = Array.from(
    document.querySelectorAll<HTMLButtonElement>('[role="tab"]'),
  ).find((t) => t.textContent === label);
  if (!tab) throw new Error(`no settings category ${label}`);
  await act(async () => {
    tab.click();
  });
}

/** A computer whose video memory Kotoba can read. */
const readableGpu = async () => ({
  available: true,
  total_mb: 20000,
  used_mb: 5000,
  budget_mb: 16000,
  reserve_mb: 4096,
  others_mb: 4000,
  engines: {},
  pressure: false,
});

describe("SettingsDialog", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    state.settings = baseSettings();
    state.engines = [kokoroEngine()];
    state.loadSettings = vi.fn();
    state.saveSettings = vi.fn(async (update: object) => {
      state.settings = { ...state.settings!, ...update };
    });
    getEnginePool.mockReset();
    getEnginePool.mockImplementation(async () => pool());
    getGpuStatus.mockReset();
    getGpuStatus.mockImplementation(async () => ({
      available: false,
      total_mb: null,
      used_mb: null,
      budget_mb: null,
      reserve_mb: 4096,
      others_mb: null,
      engines: {},
      pressure: false,
    }));
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(async () => {
    await act(async () => {
      root.unmount();
    });
    container.remove();
    document.body.removeAttribute("data-modal-open");
    delete window.kotobaDesktop; // desktop-mode tests stub this per-test
  });

  it("shows the saved voice and speed", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Voices");

    expect(state.loadSettings).not.toHaveBeenCalled(); // settings already present, no fetch needed
    const voiceButton = container.querySelector(
      ".settings-voice-button",
    ) as HTMLButtonElement;
    expect(voiceButton.textContent).toBe("Kokoro · Heart");
    const keep = container.querySelector<HTMLInputElement>("#settings-keep-earlier-voices")!;
    expect(keep.checked).toBe(true);
    await act(async () => keep.click());
    expect(state.saveSettings).toHaveBeenCalledWith({ keep_earlier_voices: false });
    await selectCategory("Playback");
    const speedSelect = container.querySelector(
      "#settings-default-speed",
    ) as HTMLSelectElement;
    expect(speedSelect.value).toBe("1.0");
  });

  it("shows listening stats as a category and opens a clicked book", async () => {
    const onOpenBook = vi.fn();
    await act(async () => {
      root.render(
        <SettingsDialog onClose={() => {}} onOpenBook={onOpenBook} />,
      );
    });
    await selectCategory("Listening stats");

    const stats = container.querySelector<HTMLButtonElement>(
      '[data-testid="stats"]',
    );
    expect(stats).toBeTruthy();
    await act(async () => {
      stats!.click();
    });
    expect(onOpenBook).toHaveBeenCalledWith("doc-1");
    await selectCategory("Performance"); // the last category is remembered across opens
  });

  it("fetches settings on open when the store hasn't loaded them yet", async () => {
    state.settings = null;
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    expect(state.loadSettings).toHaveBeenCalledTimes(1);
    expect(container.querySelector(".settings-loading")).toBeTruthy();
  });

  it("voice per language: only the chosen languages, an Add menu with every language, each opening the voice menu", async () => {
    const engine = kokoroEngine();
    engine.voices = [
      { id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" },
      { id: "bf_emma", name: "Emma", language: "en-GB", language_label: "British English" },
      { id: "ef_dora", name: "Dora", language: "es", language_label: "Spanish", installed: false },
      { id: "em_alex", name: "Alex", language: "es", language_label: "Spanish" },
      { id: "if_sara", name: "Sara", language: "it", language_label: "Italian", installed: false },
    ];
    state.engines = [engine];
    state.settings = { ...state.settings!, preferred_voices: { kokoro: { es: "ef_dora" } } };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Voices");

    // No row per language: only Spanish, which has a voice chosen.
    expect(container.querySelector("#settings-language-voice-it")).toBeNull();
    expect(container.querySelector("#settings-language-voice-en")).toBeNull();
    const spanish = container.querySelector<HTMLButtonElement>("#settings-language-voice-es")!;
    expect(spanish.textContent).toBe("kokoro · Dora");
    expect(container.querySelector("#settings-language-voices select")).toBeNull();

    // Add language is the app's menu, with the other languages, English included.
    const add = container.querySelector<HTMLButtonElement>("#settings-language-voice-add")!;
    await act(async () => add.click());
    const items = [...container.querySelectorAll<HTMLButtonElement>('[role="menu"] [role="menuitem"]')];
    expect(items.map((i) => i.textContent)).toEqual(["English", "Italian"]);
    await act(async () => items[0].click());
    expect(document.querySelector('[role="dialog"][aria-label="Voice for English"]')).not.toBeNull();
    expect(document.querySelector('[role="radiogroup"][aria-label="Voice model"]')).not.toBeNull();
    const cancel = [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === "Cancel")!;
    await act(async () => cancel.click());

    // A chosen language's button opens the same menu; "Use automatic" removes it.
    await act(async () => spanish.click());
    const automatic = [...document.querySelectorAll<HTMLButtonElement>("button")].find((b) => b.textContent === "Use automatic")!;
    await act(async () => automatic.click());
    expect(state.saveSettings).toHaveBeenLastCalledWith({ preferred_voices: {} });
  });

  it("changing the speed select saves just the speed", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Playback");

    const speedSelect = container.querySelector(
      "#settings-default-speed",
    ) as HTMLSelectElement;
    await act(async () => {
      speedSelect.value = "2.0";
      speedSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });

    expect(state.saveSettings).toHaveBeenCalledWith(
      { default_speed: 2.0 },
    );
  });

  it("toggling a skip checkbox saves just that switch", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Text to skip");

    const captionsCheckbox = container.querySelector<HTMLInputElement>(
      "#settings-skip-captions",
    );
    expect(captionsCheckbox).toBeTruthy();
    await act(async () => {
      captionsCheckbox!.click();
    });

    expect(state.saveSettings).toHaveBeenCalledWith(
      { default_skip_captions: true },
    );
  });

  it("choosing a different voice via the embedded EngineVoicePicker saves it and updates the summary", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Voices");

    const voiceButton = container.querySelector(
      ".settings-voice-button",
    ) as HTMLButtonElement;
    await act(async () => {
      voiceButton.dispatchEvent(
        new MouseEvent("click", { bubbles: true, cancelable: true }),
      );
    });
    expect(container.querySelector(".voice-picker")).toBeTruthy();

    const voiceRows = Array.from(
      container.querySelectorAll<HTMLButtonElement>(".voice-row-select"),
    );
    const bellaRow = voiceRows.find((row) =>
      row.textContent?.includes("Bella"),
    );
    expect(bellaRow).toBeTruthy();
    await act(async () => {
      bellaRow!.dispatchEvent(
        new MouseEvent("click", { bubbles: true, cancelable: true }),
      );
    });

    // Picker closes itself after selection; the dialog's own summary updates.
    expect(container.querySelector(".voice-picker")).toBeFalsy();
    const updatedVoiceButton = container.querySelector(
      ".settings-voice-button",
    ) as HTMLButtonElement;
    expect(updatedVoiceButton.textContent).toBe("Kokoro · Bella");

    expect(state.saveSettings).toHaveBeenCalledWith(
      {
        default_engine_id: "kokoro",
        default_voice_id: "af_bella",
      },
    );
  });

  it("says why a change didn't save, and goes back to the saved value", async () => {
    state.saveSettings = vi.fn(async () => {
      throw new Error("boom");
    });
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Text to skip");
    const tables = container.querySelector<HTMLInputElement>("#settings-skip-tables")!;
    await act(async () => tables.click());

    const row = tables.closest(".settings-item")!;
    expect(row.querySelector('[role="alert"]')?.textContent).toBe("boom");
    expect(container.querySelectorAll(".settings-error")).toHaveLength(1);
    expect(tables.checked).toBe(false);
  });

  it("shows a change at once and sends changes one after another", async () => {
    const finish: (() => void)[] = [];
    state.saveSettings = vi.fn((update: object) => {
      return new Promise<void>((resolve) => {
        finish.push(() => {
          state.settings = { ...state.settings!, ...update };
          resolve();
        });
      });
    });
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Text to skip");
    const tables = () => container.querySelector<HTMLInputElement>("#settings-skip-tables")!;
    await act(async () => tables().click()); // on
    expect(tables().checked).toBe(true);
    await act(async () => tables().click()); // and off again, before the first is saved
    expect(tables().checked).toBe(false);
    expect(state.saveSettings).toHaveBeenCalledTimes(1);

    await act(async () => finish[0]());
    expect(tables().checked).toBe(false); // the first answer doesn't undo the second change
    expect(state.saveSettings).toHaveBeenCalledTimes(2);
    expect(state.saveSettings).toHaveBeenLastCalledWith({ default_skip_tables: false });
    await act(async () => finish[1]());
    expect(tables().checked).toBe(false);
  });

  it("renders a budget bar with per-engine segments once GET /api/gpu resolves", async () => {
    getGpuStatus.mockImplementation(async () => ({
      available: true,
      total_mb: 20000,
      used_mb: 5000,
      budget_mb: 16000,
      reserve_mb: 4000,
      others_mb: 4000,
      engines: { kokoro: 1000 },
      pressure: false,
    }));
    state.engines = [{ ...kokoroEngine(), loaded: true, vram_used_mb: 1000 }];
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
      await Promise.resolve();
      await Promise.resolve();
    });
    await selectCategory("Performance");

    const bar = container.querySelector(".settings-gpu-budget-bar");
    expect(bar).toBeTruthy();
    expect(
      bar?.querySelectorAll(".settings-gpu-budget-seg-engine"),
    ).toHaveLength(1);
    expect(bar?.querySelector(".settings-gpu-budget-seg-others")).toBeTruthy();
    expect(
      container.querySelector(".settings-gpu-budget-legend")?.textContent,
    ).toContain("Other apps 3.9 GB");
  });

  it("shows an unavailable message instead of a bar when the governor is disabled", async () => {
    // Default `getGpuStatus` mock (see beforeEach) already reports
    // `available: false` -- covers "no GPU sysfs on this host".
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
      await Promise.resolve();
      await Promise.resolve();
    });
    await selectCategory("Performance");

    expect(
      container.querySelector(".settings-gpu-budget-unavailable"),
    ).toBeTruthy();
    expect(container.querySelector(".settings-gpu-budget-bar")).toBeFalsy();
    // Nothing to keep free where it can't be read.
    expect(container.querySelector("#settings-vram-reserve")).toBeFalsy();
  });

  it("opens on the requested category and group, else the last-used one", async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    await act(async () => {
      root.render(
        <SettingsDialog
          onClose={() => {}}
          initialCategory="performance"
          scrollTo="settings-preparing-books"
        />,
      );
      await Promise.resolve();
    });
    expect(container.querySelector("#settings-preparing-books")).toBeTruthy();
    expect(scroll).toHaveBeenCalled();
  });

  describe("parallel prepare", () => {
    async function open(): Promise<HTMLInputElement> {
      await act(async () => {
        root.render(<SettingsDialog onClose={() => {}} />);
        await Promise.resolve();
        await Promise.resolve();
      });
      await selectCategory("Performance");
      return container.querySelector<HTMLInputElement>(
        "#settings-parallel-prepare",
      )!;
    }
    async function type(input: HTMLInputElement, value: string): Promise<void> {
      await act(async () => {
        const set = Object.getOwnPropertyDescriptor(
          HTMLInputElement.prototype,
          "value",
        )!.set!;
        set.call(input, value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    }
    async function blur(input: HTMLInputElement): Promise<void> {
      await act(async () => {
        input.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
        await Promise.resolve();
      });
    }

    it("is a number input 1-24, empty (placeholder 'Automatic') by default, with the engines-per-book description", async () => {
      const input = await open();
      expect(input.type).toBe("number");
      expect([input.min, input.max, input.step]).toEqual(["1", "24", "1"]);
      expect(input.value).toBe("");
      expect(input.placeholder).toBe("Automatic");
      expect(container.textContent).toContain("Engines per book");
      expect(container.textContent).toContain(
        "Automatic adds engines while there's video memory and RAM to spare",
      );
      expect(container.textContent).toContain(
        "Enter a number to always use exactly that many.",
      );
      expect(container.textContent).not.toContain(
        "Takes effect after restarting",
      );
    });

    it("saves a typed limit on blur and null when the field is cleared", async () => {
      state.settings = { ...baseSettings(), parallel_prepare: null };
      const input = await open();
      await type(input, "3");
      await blur(input);
      expect(state.saveSettings).toHaveBeenCalledWith({ parallel_prepare: 3 });
      state.settings = { ...baseSettings(), parallel_prepare: 3 };
      state.saveSettings.mockClear();
      await type(input, "");
      await blur(input);
      expect(state.saveSettings).toHaveBeenCalledWith({
        parallel_prepare: null,
      });
    });

    it("rejects 0, 25 and non-whole numbers without saving", async () => {
      const input = await open();
      for (const bad of ["0", "25", "2.5", "-1"]) {
        await type(input, bad);
        await blur(input);
        expect(container.textContent).toContain(
          "Enter a whole number from 1 to 24",
        );
      }
      expect(state.saveSettings).not.toHaveBeenCalled();
    });

    it("does not save an unchanged empty field", async () => {
      const input = await open();
      await blur(input);
      expect(state.saveSettings).not.toHaveBeenCalled();
    });

    it("shows the live status line for each state, updated by the engines.pool event", async () => {
      getEnginePool.mockImplementation(async () =>
        pool({ running: 3, desired: 3, per_engine_mb: 1600 }),
      );
      await open();
      const status = () =>
        container.querySelector("#settings-pool-status")!.textContent;
      expect(status()).toBe("Now: 3 engines · 4.7 GB of video memory");
      await act(async () =>
        sse.handlers["engines.pool"](pool({ running: 1, reason: "low_vram" })),
      );
      expect(status()).toBe("1 engine — not enough free video memory");
      await act(async () =>
        sse.handlers["engines.pool"](
          pool({ running: 1, auto_available: false, reason: "cpu" }),
        ),
      );
      expect(status()).toBe("1 engine on this computer");
    });
  });

  it("blurring the VRAM-reserve input commits it via saveSettings", async () => {
    getGpuStatus.mockImplementation(readableGpu);
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Performance");

    const input = container.querySelector<HTMLInputElement>(
      "#settings-vram-reserve",
    )!;
    // Asked in GB, like the meter (#287); saved in MB.
    expect(input.value).toBe("4");
    expect(input.nextElementSibling?.textContent).toBe("GB");

    // React tracks a controlled input's value via a hidden property set by
    // the native `value` setter -- assigning `input.value = ...` directly
    // (bypassing that setter, as jsdom's own property does) leaves React
    // thinking nothing changed, so `onChange` never fires. Go through the
    // native prototype setter instead, the standard workaround.
    const nativeSetter = Object.getOwnPropertyDescriptor(
      window.HTMLInputElement.prototype,
      "value",
    )!.set!;
    await act(async () => {
      nativeSetter.call(input, "2.5");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => {
      input.dispatchEvent(new Event("focusout", { bubbles: true }));
      await Promise.resolve();
    });

    expect(state.saveSettings).toHaveBeenCalledWith({ vram_reserve_mb: 2560 });
  });

  it("says so beside a reserve of more than the card has (#232)", async () => {
    getGpuStatus.mockImplementation(readableGpu);
    state.settings = { ...baseSettings(), vram_reserve_mb: 24000 };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Performance");
    await act(async () => {
      await Promise.resolve();
    });
    expect(container.textContent).toContain("More than this card has (19.5 GB): nothing can be prepared.");
    const input = container.querySelector<HTMLInputElement>("#settings-vram-reserve")!;
    expect(input.max).toBe("19.53");
  });

  it("does not call saveSettings on blur when the reserve input is unchanged", async () => {
    getGpuStatus.mockImplementation(readableGpu);
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Performance");

    const input = container.querySelector<HTMLInputElement>(
      "#settings-vram-reserve",
    )!;
    await act(async () => {
      input.dispatchEvent(new Event("focusout", { bubbles: true }));
      await Promise.resolve();
    });

    expect(state.saveSettings).not.toHaveBeenCalled();
  });

  it("renders the library folder path field empty when unset", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const input = container.querySelector<HTMLInputElement>(
      "#settings-library-path",
    )!;
    expect(input.value).toBe("");
    expect(input.placeholder).toBe("/home/you/Books");
    expect(
      container.querySelector(".settings-library-caption")?.textContent,
    ).toContain("home directory");
  });

  it("seeds the library folder path field from settings when already set", async () => {
    state.settings = {
      ...baseSettings(),
      library_folder_path: "/home/user/Books",
    };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const input = container.querySelector<HTMLInputElement>(
      "#settings-library-path",
    )!;
    expect(input.value).toBe("/home/user/Books");
  });

  it("Rescan now syncs the library folder and says what it found", async () => {
    state.settings = {
      ...baseSettings(),
      library_folder_path: "/home/user/Books",
    };
    syncLibrary.mockClear();
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const button = container.querySelector<HTMLButtonElement>(
      ".settings-library-rescan-button",
    )!;
    expect(button.textContent).toBe("Rescan now");
    await act(async () => {
      button.click();
    });
    expect(syncLibrary).toHaveBeenCalledTimes(1);
    expect(state.loadLibrary).toHaveBeenCalled();
    expect(
      container.querySelector(".settings-library-rescan [role=status]")
        ?.textContent,
    ).toBe("Imported 2 new books");
  });

  it("offers no Rescan now without a library folder", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");
    expect(container.querySelector(".settings-library-rescan-button")).toBeNull();
  });

  it("blurring the library folder path input commits it via saveSettings", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const input = container.querySelector<HTMLInputElement>(
      "#settings-library-path",
    )!;
    const nativeSetter = Object.getOwnPropertyDescriptor(
      window.HTMLInputElement.prototype,
      "value",
    )!.set!;
    await act(async () => {
      nativeSetter.call(input, "/home/user/Books");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => {
      input.dispatchEvent(new Event("focusout", { bubbles: true }));
      await Promise.resolve();
    });

    expect(state.saveSettings).toHaveBeenCalledWith({
      library_folder_path: "/home/user/Books",
    });
  });

  it("does not call saveSettings on blur when the library folder path is unchanged", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const input = container.querySelector<HTMLInputElement>(
      "#settings-library-path",
    )!;
    await act(async () => {
      input.dispatchEvent(new Event("focusout", { bubbles: true }));
      await Promise.resolve();
    });

    expect(state.saveSettings).not.toHaveBeenCalled();
  });

  it("shows the server's rejection message and keeps the typed value on a bad library folder path", async () => {
    state.saveSettings = vi.fn(async () => {
      throw new Error(
        "path is not under LIBRARY_MOUNT_DIR -- edit .env and restart",
      );
    });
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const input = container.querySelector<HTMLInputElement>(
      "#settings-library-path",
    )!;
    const nativeSetter = Object.getOwnPropertyDescriptor(
      window.HTMLInputElement.prototype,
      "value",
    )!.set!;
    await act(async () => {
      nativeSetter.call(input, "/etc/not-allowed");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => {
      input.dispatchEvent(new Event("focusout", { bubbles: true }));
      await Promise.resolve();
    });

    expect(
      container.querySelector(".settings-group .settings-error")?.textContent,
    ).toBe("path is not under LIBRARY_MOUNT_DIR -- edit .env and restart");
    // Convention (matching the VRAM-reserve field): the bad value stays in
    // the input rather than reverting, so the user can see/fix what they typed.
    expect(input.value).toBe("/etc/not-allowed");
  });

  it("shows the speech-engine device choice on Performance only inside the desktop app", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Performance");
    expect(container.querySelector("#settings-compute-device")).toBeFalsy();
    act(() => root.unmount());

    window.kotobaDesktop = {
      pickFolder: vi.fn(async () => null),
      compute: {
        get: vi.fn(async () => ({
          choice: "auto" as const,
          active: "cpu",
          overridden: false,
          choices: ["auto" as const, "cpu" as const],
          hardware: { cuda: false, rocm: false },
        })),
        set: vi.fn(async () => true),
        restart: vi.fn(async () => true),
      },
    };
    root = createRoot(container);
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Performance");
    expect(
      container.querySelector<HTMLSelectElement>("#settings-compute-device")
        ?.value,
    ).toBe("auto");
  });

  it.each([
    {
      name: "a CPU-only platform (Windows)",
      choices: ["auto", "cpu"] as const,
      active: "cpu",
      gpu: false,
    },
    {
      name: "the CPU of a computer with a graphics card",
      choices: ["auto", "cpu", "rocm", "cuda"] as const,
      active: "cpu",
      gpu: false,
    },
    {
      name: "a graphics card",
      choices: ["auto", "cpu", "rocm", "cuda"] as const,
      active: "rocm",
      gpu: true,
    },
  ])(
    "Performance on $name: video memory only where it matters",
    async ({ choices, active, gpu }) => {
      window.kotobaDesktop = {
        pickFolder: vi.fn(async () => null),
        compute: {
          get: vi.fn(async () => ({
            choice: "auto" as const,
            active,
            overridden: false,
            choices: [...choices],
            hardware: { cuda: false, rocm: false },
          })),
          set: vi.fn(async () => true),
          restart: vi.fn(async () => true),
        },
      };
      getGpuStatus.mockImplementation(readableGpu);
      await act(async () => {
        root.render(<SettingsDialog onClose={() => {}} />);
      });
      await selectCategory("Performance");
      expect(
        Boolean(container.querySelector("#settings-parallel-prepare")),
      ).toBe(gpu);
      expect(Boolean(container.querySelector("#settings-vram-reserve"))).toBe(
        gpu,
      );
      expect(Boolean(container.querySelector("#settings-cpu-only-note"))).toBe(
        !gpu,
      );
      // "Show speed" is useful on the CPU too.
      expect(container.querySelector("#settings-queue-speed")).toBeTruthy();
    },
  );

  it("renders the text input, not the folder-picker button, when window.kotobaDesktop is absent (browser mode)", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    expect(
      container.querySelector<HTMLInputElement>("#settings-library-path"),
    ).toBeTruthy();
    expect(
      container.querySelector(".settings-library-choose-button"),
    ).toBeFalsy();
  });

  it("renders the folder-picker button, not the text input, when window.kotobaDesktop is present (desktop mode)", async () => {
    window.kotobaDesktop = {
      pickFolder: vi.fn(async () => "/home/user/Books"),
    };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    expect(container.querySelector("#settings-library-path")).toBeFalsy();
    expect(
      container.querySelector(".settings-library-choose-button"),
    ).toBeTruthy();
    expect(
      container.querySelector(".settings-library-path-display")?.textContent,
    ).toBe("Not set");
    expect(
      container.querySelector(".settings-library-caption")?.textContent,
    ).toContain("home folder");
    // Nothing to clear yet -- no path is set.
    expect(
      container.querySelector(".settings-library-clear-button"),
    ).toBeFalsy();
  });

  it("picking a folder commits it through the same saveSettings call the text input uses", async () => {
    const pickFolder = vi.fn(async () => "/home/user/Books");
    window.kotobaDesktop = { pickFolder };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const chooseButton = container.querySelector<HTMLButtonElement>(
      ".settings-library-choose-button",
    )!;
    await act(async () => {
      chooseButton.dispatchEvent(
        new MouseEvent("click", { bubbles: true, cancelable: true }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(pickFolder).toHaveBeenCalledWith(undefined); // no path set yet -- no defaultPath
    expect(state.saveSettings).toHaveBeenCalledWith({
      library_folder_path: "/home/user/Books",
    });
    expect(
      container.querySelector(".settings-library-path-display")?.textContent,
    ).toBe("/home/user/Books");
  });

  it("passes the current path as defaultPath to the picker", async () => {
    state.settings = {
      ...baseSettings(),
      library_folder_path: "/home/user/Books",
    };
    const pickFolder = vi.fn(async () => "/home/user/Books2");
    window.kotobaDesktop = { pickFolder };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const chooseButton = container.querySelector<HTMLButtonElement>(
      ".settings-library-choose-button",
    )!;
    await act(async () => {
      chooseButton.dispatchEvent(
        new MouseEvent("click", { bubbles: true, cancelable: true }),
      );
      await Promise.resolve();
    });

    expect(pickFolder).toHaveBeenCalledWith("/home/user/Books");
  });

  it("cancelling the picker (null) commits nothing", async () => {
    const pickFolder = vi.fn(async () => null);
    window.kotobaDesktop = { pickFolder };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const chooseButton = container.querySelector<HTMLButtonElement>(
      ".settings-library-choose-button",
    )!;
    await act(async () => {
      chooseButton.dispatchEvent(
        new MouseEvent("click", { bubbles: true, cancelable: true }),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(state.saveSettings).not.toHaveBeenCalled();
    expect(
      container.querySelector(".settings-library-path-display")?.textContent,
    ).toBe("Not set");
  });

  it("Clear commits an empty path", async () => {
    state.settings = {
      ...baseSettings(),
      library_folder_path: "/home/user/Books",
    };
    window.kotobaDesktop = { pickFolder: vi.fn(async () => null) };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Library");

    const clearButton = container.querySelector<HTMLButtonElement>(
      ".settings-library-clear-button",
    )!;
    await act(async () => {
      clearButton.dispatchEvent(
        new MouseEvent("click", { bubbles: true, cancelable: true }),
      );
      await Promise.resolve();
    });

    expect(state.saveSettings).toHaveBeenCalledWith({
      library_folder_path: "",
    });
    expect(
      container.querySelector(".settings-library-path-display")?.textContent,
    ).toBe("Not set");
    expect(
      container.querySelector(".settings-library-clear-button"),
    ).toBeFalsy();
  });

  it("closes on Escape", async () => {
    const onClose = vi.fn();
    await act(async () => {
      root.render(<SettingsDialog onClose={onClose} />);
    });

    await act(async () => {
      document.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "Escape",
          bubbles: true,
          cancelable: true,
        }),
      );
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("moves focus in, keeps Tab inside and gives focus back on closing", async () => {
    const opener = document.createElement("button");
    document.body.appendChild(opener);
    opener.focus();
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} initialCategory="skip" />);
    });
    const tab = container.querySelector<HTMLElement>("#settings-tab-skip")!;
    const last = container.querySelector<HTMLElement>("#settings-skip-credits")!;
    expect(document.activeElement).toBe(tab);
    const press = (shiftKey: boolean) =>
      document.activeElement!.dispatchEvent(
        new KeyboardEvent("keydown", { key: "Tab", shiftKey, bubbles: true, cancelable: true }),
      );
    await act(async () => void press(true));
    expect(document.activeElement).toBe(last);
    await act(async () => void press(false));
    expect(document.activeElement).toBe(tab);
    await act(async () => root.render(null));
    expect(document.activeElement).toBe(opener);
    opener.remove();
  });

  it("walks the categories with the arrow keys", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} initialCategory="voices" />);
    });
    const press = async (key: string) =>
      act(async () => {
        document.activeElement!.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true }));
      });
    await press("ArrowDown");
    expect(document.activeElement?.id).toBe("settings-tab-playback");
    expect(container.querySelector(".settings-pane-title")?.textContent).toBe("Playback");
    await press("Home");
    await press("ArrowUp"); // round to the end
    expect(document.activeElement?.id).toBe("settings-tab-stats");
    expect(container.querySelectorAll('[role="tab"][tabindex="0"]')).toHaveLength(1);
  });

  it("Escape in the voice picker closes only the picker", async () => {
    const onClose = vi.fn();
    await act(async () => {
      root.render(<SettingsDialog onClose={onClose} initialCategory="voices" />);
    });
    await act(async () => container.querySelector<HTMLElement>(".settings-voice-button")!.click());
    expect(container.querySelector(".voice-picker")).toBeTruthy();
    const escape = () =>
      act(async () => {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
      });
    await escape();
    expect(container.querySelector(".voice-picker")).toBeNull();
    expect(onClose).not.toHaveBeenCalled();
    await escape();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("shows the category sidebar and switches panes, remembering the last category", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    const tabs = Array.from(container.querySelectorAll('[role="tab"]')).map(
      (t) => t.textContent,
    );
    // No General or Backup: those are the desktop app's.
    expect(tabs).toEqual([
      "Voices",
      "Playback",
      "Text to skip",
      "Book languages",
      "Library",
      "Storage",
      "Performance",
      "Listening stats",
    ]);
    await selectCategory("Voices");
    expect(container.querySelector("#settings-default-speed")).toBeNull();

    await selectCategory("Playback");
    expect(container.querySelector(".settings-pane-title")?.textContent).toBe(
      "Playback",
    );
    expect(container.querySelector("#settings-default-speed")).toBeTruthy();

    // Reopening in the same session lands on the last-opened category.
    await act(async () => {
      root.unmount();
    });
    root = createRoot(container);
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    expect(container.querySelector(".settings-pane-title")?.textContent).toBe(
      "Playback",
    );
  });

  it("has theme and updates under General in the desktop app", async () => {
    window.kotobaDesktop = {
      pickFolder: vi.fn(async () => null),
      theme: { get: async () => "dark" as const, set: async (t) => t },
      updates: {
        get: async () => ({ currentVersion: "1.2.3", weekly: false, checkedAt: null, available: null, packageManager: null }),
        check: async () => ({ error: "offline" }),
        setWeekly: async () => {
          throw new Error("unused");
        },
        onFound: () => () => {},
      },
    };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} initialCategory="general" />);
    });
    expect([...container.querySelectorAll(".settings-group-title")].map((h) => h.textContent)).toEqual([
      "Appearance",
      "Updates",
    ]);
    expect(container.textContent).toContain("You have Kotoba 1.2.3.");
  });

  it("skip photo credits defaults on and toggling saves immediately", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Text to skip");
    const toggle = container.querySelector<HTMLInputElement>(
      "#settings-skip-credits",
    )!;
    expect(toggle.checked).toBe(true); // absent in settings -> on
    await act(async () => {
      toggle.click();
      await Promise.resolve();
    });
    expect(state.saveSettings).toHaveBeenCalledWith({ skip_credits: false });
    expect(container.querySelector(".modal-overlay")).toBeTruthy();
  });

  it("start-at-first-chapter defaults on and toggling saves immediately", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Text to skip");
    const toggle = container.querySelector<HTMLInputElement>(
      "#settings-start-at-body",
    )!;
    expect(container.textContent).toContain("Start books at the first chapter");
    expect(toggle.checked).toBe(true);
    await act(async () => {
      toggle.click();
      await Promise.resolve();
    });
    expect(state.saveSettings).toHaveBeenCalledWith({ start_at_body: false });
  });

  it("auto-rewind defaults on and toggling saves immediately", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Playback");
    const toggle = container.querySelector<HTMLInputElement>(
      "#settings-auto-rewind",
    )!;
    expect(toggle.checked).toBe(true);
    await act(async () => {
      toggle.click();
      await Promise.resolve();
    });
    expect(state.saveSettings).toHaveBeenCalledWith({ auto_rewind: false });
  });

  it("skip intervals default to 15 / 30 and saving a change sends just that field", async () => {
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Playback");
    const back = container.querySelector<HTMLSelectElement>(
      "#settings-skip-back",
    )!;
    const fwd = container.querySelector<HTMLSelectElement>(
      "#settings-skip-forward",
    )!;
    expect(back.value).toBe("15");
    expect(fwd.value).toBe("30");
    expect([...back.options].map((o) => o.value)).toEqual([
      "10",
      "15",
      "30",
      "45",
      "60",
    ]);
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(
        HTMLSelectElement.prototype,
        "value",
      )!.set!;
      setter.call(fwd, "45");
      fwd.dispatchEvent(new Event("change", { bubbles: true }));
      await Promise.resolve();
    });
    expect(state.saveSettings).toHaveBeenCalledWith({ skip_forward_s: 45 });
  });

  it("skip photo credits reflects the stored setting", async () => {
    state.settings = { ...baseSettings(), skip_credits: false };
    await act(async () => {
      root.render(<SettingsDialog onClose={() => {}} />);
    });
    await selectCategory("Text to skip");
    expect(
      container.querySelector<HTMLInputElement>("#settings-skip-credits")!
        .checked,
    ).toBe(false);
  });

  describe("Storage category", () => {
    it("offers four audio qualities, defaults to 24 kbps, and saves a change", async () => {
      await act(async () => {
        root.render(<SettingsDialog onClose={() => {}} />);
      });
      await selectCategory("Storage");
      const quality = document.querySelector<HTMLSelectElement>(
        "#settings-audio-quality",
      )!;
      expect(quality.value).toBe("24");
      expect([...quality.options].map((o) => o.value)).toEqual([
        "16",
        "24",
        "32",
        "48",
      ]);
      await act(async () => {
        const setter = Object.getOwnPropertyDescriptor(
          HTMLSelectElement.prototype,
          "value",
        )!.set!;
        setter.call(quality, "16");
        quality.dispatchEvent(new Event("change", { bubbles: true }));
      });
      expect(state.saveSettings).toHaveBeenCalledWith({
        opus_bitrate_kbps: 16,
      });
    });
  });
});
