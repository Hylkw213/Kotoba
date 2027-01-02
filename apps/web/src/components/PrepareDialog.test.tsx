import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document, Engine, VoiceModel } from "../api/types";
import { PrepareDialog, defaultVoice, modelSpeaks } from "./PrepareDialog";

const reader = vi.hoisted(() => ({
  engines: [] as Engine[],
  currentDocId: null as string | null,
  settings: { favourite_voices: [] } as { favourite_voices: { engine_id: string; voice_id: string }[] },
  loadSettings: vi.fn(async () => {}),
  toggleFavouriteVoice: vi.fn(async () => {}),
  synthesisProgress: {} as Record<string, { fraction: number }>,
  updateDocumentSettingsById: vi.fn(async () => {}),
  enqueueGeneration: vi.fn(async () => {}),
}));
vi.mock("../store/reader", () => ({
  useReaderStore: (selector: (s: typeof reader) => unknown) => selector(reader),
}));
const models = vi.hoisted(() => ({
  models: [] as VoiceModel[],
  loaded: true,
  load: vi.fn(async () => {}),
  download: vi.fn(async () => {}),
  cancelDownload: vi.fn(async () => {}),
  removeDownload: vi.fn(async () => {}),
}));
vi.mock("../store/models", () => ({
  useModelsStore: (selector: (s: typeof models) => unknown) => selector(models),
}));
// The shipped samples: every model's voices, also those not downloaded.
const shipped = vi.hoisted(() => ({
  index: {
    kokoro: [{ id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" }],
    kitten: [
      { id: "en_grace", name: "Grace", language: "en-US", language_label: "American English" },
      { id: "nl_sanne", name: "Sanne", language: "nl", language_label: "Dutch" },
      { id: "nl_daan", name: "Daan", language: "nl", language_label: "Dutch" },
    ],
    zonos: [
      { id: "nl_Savannah", name: "Savannah", language: "nl", language_label: "Dutch", description: "Warm" },
      { id: "nl_Wyatt", name: "Wyatt", language: "nl", language_label: "Dutch" },
    ],
  } as Record<string, Engine["voices"]>,
}));
vi.mock("../lib/voiceSamples", async (orig) => ({
  ...(await orig<typeof import("../lib/voiceSamples")>()),
  loadSampleIndex: async () => shipped.index,
}));
const played: string[] = [];

function engine(id: string, voices: Engine["voices"]): Engine {
  return {
    id, display_name: id, coresident: true, default_voice: voices[0]?.id ?? "", availability: "ready", loaded: true,
    warm: true, device: "cpu", max_chars: 300, supports_speed: true, timing_source: "native", voices,
  } as Engine;
}

function model(id: string, over: Partial<VoiceModel> = {}): VoiceModel {
  return {
    id, display_name: id[0].toUpperCase() + id.slice(1), description: null, license: "Apache-2.0", optional: id !== "kokoro",
    gpu_only: false, enabled: true, downloaded: true, state: "ready", progress: null, error: null, download_mb: 300,
    on_disk_mb: 300, device: "cpu", speed_x: 4, speed_measured: false, languages: [], timing_source: "native", ...over,
  };
}

const kokoro = engine("kokoro", [{ id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" }]);
const kitten = engine("kitten", [
  { id: "en_grace", name: "Grace", language: "en-US", language_label: "American English" },
  { id: "nl_sanne", name: "Sanne", language: "nl", language_label: "Dutch" },
]);

function doc(over: Partial<Document> = {}): Document {
  return { id: "d1", title: "Het boek", engine_id: "kokoro", voice_id: "af_heart", language: "nl", total_words: 155 * 60 * 2, speed: 1, ...over } as Document;
}

describe("PrepareDialog", () => {
  let root: Root;
  let container: HTMLDivElement;

  beforeEach(() => {
    reader.engines = [kokoro, kitten];
    reader.synthesisProgress = {};
    reader.updateDocumentSettingsById.mockClear();
    reader.enqueueGeneration.mockClear();
    models.download.mockClear();
    models.cancelDownload.mockClear();
    models.removeDownload.mockClear();
    played.length = 0;
    vi.spyOn(window.HTMLMediaElement.prototype, "play").mockImplementation(function (this: HTMLMediaElement) {
      played.push(this.src);
      return Promise.resolve();
    });
    vi.spyOn(window.HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
    models.models = [model("kokoro", { speed_x: 5, languages: ["en-US"] }), model("kitten", { speed_x: 4, languages: ["en-US", "nl"] }), model("zonos", { enabled: false, downloaded: false, state: "off", download_mb: 2545, speed_x: 1.5, languages: ["nl"] })];
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    root.unmount();
    container.remove();
  });

  const scope = (value: string) => container.querySelector<HTMLInputElement>(`.prepare-scope input[value="${value}"]`);
  const prepare = () => act(async () => [...container.querySelectorAll("button")].find((b) => b.textContent === "Prepare")!.click());
  const halfway = { engine_id: "kitten", voice_id: "nl_sanne", reading_progress: 0.5, position_sentence_id: "b9:s1" };

  it("prepares a book in progress from where you are, unless the whole book is chosen", async () => {
    await act(async () => root.render(<PrepareDialog doc={doc(halfway)} onClose={() => {}} />));
    expect(scope("rest")!.checked).toBe(true);
    expect(container.querySelector(".prepare-scope")!.textContent).toContain("From where you are (50%)");
    // 1 h of the 2 h is left: 15 min at 4x.
    expect(container.querySelector('[data-model="kitten"]')!.textContent).toContain("Ready in about 15 min");
    await prepare();
    expect(reader.enqueueGeneration).toHaveBeenLastCalledWith("d1", undefined, true);
    act(() => scope("whole")!.click());
    expect(container.querySelector('[data-model="kitten"]')!.textContent).toContain("Ready in about 30 min");
    await prepare();
    expect(reader.enqueueGeneration).toHaveBeenLastCalledWith("d1", undefined, false);
  });

  it("doesn't ask how much of a book that isn't started or is finished", async () => {
    await act(async () => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    expect(scope("rest")).toBeNull();
    await act(async () => root.render(<PrepareDialog doc={doc({ ...halfway, finished: true })} onClose={() => {}} />));
    expect(scope("rest")).toBeNull();
  });

  it("prepares several books each from its own place, the ones not started whole", async () => {
    const other = doc({ id: "d2", engine_id: "kitten", voice_id: "nl_sanne" });
    await act(async () => root.render(<PrepareDialog docs={[doc(halfway), other]} onClose={() => {}} />));
    expect(container.textContent).toContain("are prepared whole");
    await prepare();
    expect(reader.enqueueGeneration.mock.calls).toEqual([["d1", undefined, true], ["d2", undefined, false]]);
  });

  it.each(["Cancel", "Escape"])("adds no more books after %s while it is busy", async (how) => {
    let added = () => {};
    reader.enqueueGeneration.mockImplementationOnce(() => new Promise<void>((resolve) => (added = resolve)));
    const onClose = vi.fn();
    const onPrepared = vi.fn();
    const books = ["d1", "d2", "d3"].map((id) => doc({ id, engine_id: "kitten", voice_id: "nl_sanne" }));
    await act(async () => root.render(<PrepareDialog docs={books} onClose={onClose} onPrepared={onPrepared} />));
    await prepare();
    if (how === "Cancel") act(() => [...container.querySelectorAll("button")].find((b) => b.textContent === "Cancel")!.click());
    else act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(onClose).toHaveBeenCalledTimes(1);
    await act(async () => added());
    expect(reader.enqueueGeneration.mock.calls).toEqual([["d1", undefined, false]]);
    expect(onPrepared).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("knows which models can read the book and which voice to start on", () => {
    expect(modelSpeaks(models.models[0], kokoro, shipped.index, "nl")).toBe(false);
    expect(modelSpeaks(models.models[2], undefined, shipped.index, "nl")).toBe(true); // off: from the shipped index
    const nl = shipped.index.kitten.filter((v) => v.language === "nl");
    expect(defaultVoice(nl, kitten, "kitten", doc())).toBe("nl_sanne");
    expect(defaultVoice(nl, kitten, "kitten", doc({ engine_id: "kitten", voice_id: "nl_daan" }))).toBe("nl_daan");
  });

  it("takes as long for a book that is played faster: audio is made at normal speed", () => {
    act(() => root.render(<PrepareDialog doc={doc({ speed: 2 })} onClose={() => {}} />));
    expect(container.querySelector('[data-model="kitten"]')!.textContent).toContain("Ready in about 30 min");
    expect(container.querySelector(".prepare-summary")!.textContent).toContain("about 2 h of audio");
  });

  it("shows each model's time for this book and greys out the ones that can't read it", () => {
    act(() => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    const row = (id: string) => container.querySelector(`[data-model="${id}"]`)!;
    expect(row("kokoro").className).toContain("unavailable");
    expect(row("kokoro").textContent).toContain("Doesn't speak Dutch");
    // 2 h of audio at 4x -> 30 min; at 1.5x -> 80 min.
    expect(row("kitten").textContent).toContain("Ready in about 30 min");
    expect(row("zonos").textContent).toContain("Ready in about 1.5 h");
    expect(row("zonos").textContent).toContain("Ready in about 1.5 h · Downloads 2.5 GB first");
    expect(row("zonos").textContent).not.toMatch(/\bOff\b|Not downloaded/);
  });

  it("switches the book to the chosen model and voice, then queues it", async () => {
    const onClose = vi.fn();
    act(() => root.render(<PrepareDialog doc={doc()} onClose={onClose} />));
    const radio = container.querySelector<HTMLInputElement>('input[value="kitten"]')!;
    act(() => radio.click());
    const button = [...container.querySelectorAll("button")].find((b) => b.textContent === "Prepare")!;
    expect(button.disabled).toBe(false);
    await act(async () => button.click());
    expect(reader.updateDocumentSettingsById).toHaveBeenCalledWith("d1", { engine_id: "kitten", voice_id: "nl_sanne" });
    expect(reader.enqueueGeneration).toHaveBeenCalledWith("d1", undefined, false);
    expect(onClose).toHaveBeenCalled();
  });

  it("lists a model's voices before it is downloaded, plays each one's sample, and offers the download", async () => {
    await act(async () => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    await act(async () => container.querySelector<HTMLInputElement>('input[value="zonos"]')!.click());
    const list = container.querySelector(".prepare-voices")!;
    expect([...list.querySelectorAll("[data-voice]")].map((r) => r.getAttribute("data-voice"))).toEqual([
      "nl_Savannah",
      "nl_Wyatt",
    ]);
    expect(container.textContent).toContain("2 voices in Dutch");
    await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="Preview Wyatt"]')!.click());
    expect(played.at(-1)).toMatch(/voice-samples\/zonos\/nl_Wyatt\.opus$/);
    // Playing a voice also chooses it.
    expect(container.querySelector('[data-voice="nl_Wyatt"]')!.className).toContain("selected");
    expect([...container.querySelectorAll("button")].some((b) => b.textContent === "Prepare")).toBe(false);
    const dl = [...container.querySelectorAll("button")].find((b) => b.textContent === "Download Zonos · 2.5 GB")!;
    await act(async () => dl.click());
    expect(models.download).toHaveBeenCalledWith("zonos");
  });

  it("shows the voice panel's list: a chip per language at the top, none when there is one (#338)", async () => {
    reader.engines = [
      engine("kokoro", [
        { id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" },
        { id: "bf_emma", name: "Emma", language: "en-GB", language_label: "British English" },
        { id: "am_adam", name: "Adam", language: "en-US", language_label: "American English" },
      ]),
      kitten,
    ];
    await act(async () => root.render(<PrepareDialog doc={doc({ language: "en" })} onClose={() => {}} />));
    const chips = () => [...container.querySelectorAll<HTMLButtonElement>(".prepare-voices .voice-picker-chip")];
    const shown = () => [...container.querySelectorAll(".prepare-voices [data-voice]")].map((r) => r.getAttribute("data-voice"));
    // The chips come before the rows; the chosen voice's language starts selected.
    expect(chips().map((c) => c.firstChild?.textContent)).toEqual(["American English", "British English"]);
    expect(chips()[0].getAttribute("aria-pressed")).toBe("true");
    expect(shown()).toEqual(["af_heart", "am_adam"]);
    expect(container.textContent).toContain("3 voices in English");
    await act(async () => chips()[1].click());
    expect(shown()).toEqual(["bf_emma"]);
    // A Dutch book on Zonos: one language, so no chips.
    await act(async () => root.render(<PrepareDialog doc={doc({ engine_id: "zonos", voice_id: "nl_Wyatt" })} onClose={() => {}} />));
    expect(chips()).toEqual([]);
  });

  it("plays a model's default voice for the book's language from its row", async () => {
    await act(async () => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    await act(async () => container.querySelector<HTMLButtonElement>('[aria-label="Listen to Kitten"]')!.click());
    expect(played.at(-1)).toMatch(/voice-samples\/kitten\/nl_sanne\.opus$/);
    expect(container.querySelector('[aria-label="Stop Kitten"]')).not.toBeNull();
  });

  it("keeps the book's model and voice when they already fit, and says what will be redone otherwise", async () => {
    reader.synthesisProgress = { d1: { fraction: 0.4 } };
    act(() => root.render(<PrepareDialog doc={doc({ engine_id: "kitten", voice_id: "nl_sanne" })} onClose={() => {}} />));
    expect(container.textContent).not.toContain("prepared again");
    const button = [...container.querySelectorAll("button")].find((b) => b.textContent === "Prepare")!;
    await act(async () => button.click());
    expect(reader.updateDocumentSettingsById).not.toHaveBeenCalled();
    expect(reader.enqueueGeneration).toHaveBeenCalledWith("d1", undefined, false);
  });

  it("lists favourites of every model that can read the book; choosing one picks its model too", async () => {
    await act(async () => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    expect(container.querySelector('[aria-label="Favourites"]')).toBeNull();
    act(() => root.unmount());

    root = createRoot(container);
    reader.settings = {
      favourite_voices: [
        { engine_id: "kokoro", voice_id: "af_heart" }, // doesn't speak Dutch
        { engine_id: "zonos", voice_id: "nl_Wyatt" },
      ],
    };
    await act(async () => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    const rows = [...container.querySelectorAll<HTMLElement>('[aria-label="Favourites"] [data-voice]')];
    expect(rows.map((r) => r.dataset.voice)).toEqual(["nl_Wyatt"]);
    await act(async () => rows[0].querySelector<HTMLButtonElement>(".voice-row-select")!.click());
    expect(container.querySelector('[data-model="zonos"]')!.className).toContain("selected");
    // Its model isn't downloaded: the usual action is to download that first.
    expect([...container.querySelectorAll("button")].some((b) => b.textContent === "Download Zonos · 2.5 GB")).toBe(true);
    act(() => rows[0].querySelector<HTMLButtonElement>('[aria-label="Favourite Wyatt"]')!.click());
    expect(reader.toggleFavouriteVoice).toHaveBeenCalledWith("zonos", "nl_Wyatt");
    reader.settings = { favourite_voices: [] };
  });

  it("lets you choose a model that is still getting ready, and offers to retry one that failed", async () => {
    models.models[1] = model("kitten", { state: "loading", speed_x: 4, languages: ["en-US", "nl"] });
    models.models[2] = model("zonos", { state: "error", error: "miopenStatusUnknownError", languages: ["nl"] });
    act(() => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    expect(container.querySelector('[data-model="kitten"]')!.textContent).toContain("Getting ready…");
    act(() => container.querySelector<HTMLInputElement>('input[value="kitten"]')!.click());
    const button = [...container.querySelectorAll("button")].find((b) => b.textContent === "Prepare")!;
    expect(button.disabled).toBe(false);
    const zonos = container.querySelector('[data-model="zonos"]')!;
    expect(zonos.textContent).toContain("Couldn't start");
    expect(zonos.textContent).not.toContain("miopen");
    await act(async () => [...zonos.querySelectorAll("button")].find((b) => b.textContent === "Try again")!.click());
    expect(models.download).toHaveBeenCalledWith("zonos");
  });

  it("manages each model from its row: download, cancel, delete (asks first, says why it can't)", async () => {
    models.models[2] = model("zonos", { enabled: false, downloaded: false, state: "off", download_mb: 2545, languages: ["nl"] });
    act(() => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    const row = (id: string) => container.querySelector(`[data-model="${id}"]`)!;
    const byLabel = (id: string, label: string) => row(id).querySelector<HTMLButtonElement>(`[aria-label="${label}"]`);
    // Kokoro comes with the app: nothing to manage.
    expect(row("kokoro").querySelector("[aria-label^='Delete'], [aria-label^='Download']")).toBeNull();
    await act(async () => byLabel("zonos", "Download Zonos (2.5 GB)")!.click());
    expect(models.download).toHaveBeenCalledWith("zonos");

    models.removeDownload.mockRejectedValueOnce(new Error("Kitten is in use right now. Remove it once it has finished."));
    act(() => byLabel("kitten", "Delete Kitten's download")!.click());
    expect(row("kitten").textContent).toContain("Delete the download?");
    expect(row("kitten").textContent).not.toContain("Listen");
    await act(async () => [...row("kitten").querySelectorAll("button")].find((b) => b.textContent === "Delete")!.click());
    expect(models.removeDownload).toHaveBeenCalledWith("kitten");
    expect(container.textContent).toContain("in use right now");

    models.models[2] = model("zonos", { enabled: true, downloaded: false, state: "downloading", progress: { stage: "downloading", pct: 42 }, languages: ["nl"] });
    act(() => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    expect(row("zonos").textContent).toContain("Downloading 42%");
    await act(async () => byLabel("zonos", "Cancel downloading Zonos")!.click());
    expect(models.cancelDownload).toHaveBeenCalledWith("zonos");
  });

  it("lists a model this computer can't run dimmed, with the reason, and no action", () => {
    models.models.push(model("voxcpm", { enabled: false, downloaded: false, state: "unavailable", unavailable: "needs_gpu", languages: ["nl"] }));
    act(() => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    const vox = container.querySelector('[data-model="voxcpm"]')!;
    expect(vox.className).toContain("unavailable");
    expect(vox.textContent).toContain("Needs a graphics card");
    expect(vox.querySelector<HTMLInputElement>("input")!.disabled).toBe(true);
    expect(vox.querySelector("button")).toBeNull();
  });
});
