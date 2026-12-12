import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Document, Engine, VoiceModel } from "../api/types";
import { PrepareDialog, modelSpeaks, voicesFor } from "./PrepareDialog";

const reader = vi.hoisted(() => ({
  engines: [] as Engine[],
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
  setEnabled: vi.fn(async () => {}),
}));
vi.mock("../store/models", () => ({
  useModelsStore: (selector: (s: typeof models) => unknown) => selector(models),
}));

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
    models.setEnabled.mockClear();
    models.models = [model("kokoro", { speed_x: 5, languages: ["en-US"] }), model("kitten", { speed_x: 4, languages: ["en-US", "nl"] }), model("zonos", { enabled: false, downloaded: false, state: "off", download_mb: 2545, speed_x: 1.5, languages: ["nl"] })];
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    root.unmount();
    container.remove();
  });

  it("knows which models and voices can read the book", () => {
    expect(voicesFor(kitten, "nl").map((v) => v.id)).toEqual(["nl_sanne"]);
    expect(modelSpeaks(models.models[0], kokoro, "nl")).toBe(false);
    expect(modelSpeaks(models.models[2], undefined, "nl")).toBe(true); // off: from its language list
  });

  it("shows each model's time for this book and greys out the ones that can't read it", () => {
    act(() => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    const row = (id: string) => container.querySelector(`[data-model="${id}"]`)!;
    expect(row("kokoro").className).toContain("unavailable");
    expect(row("kokoro").textContent).toContain("Doesn't speak Dutch");
    // 2 h of audio at 4x -> 30 min; at 1.5x -> 80 min.
    expect(row("kitten").textContent).toContain("Ready in about 30 min");
    expect(row("zonos").textContent).toContain("Ready in about 1.5 h");
    expect(row("zonos").textContent).toContain("Download · 2.5 GB");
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
    expect(reader.enqueueGeneration).toHaveBeenCalledWith("d1");
    expect(onClose).toHaveBeenCalled();
  });

  it("downloads a model from the dialog", async () => {
    act(() => root.render(<PrepareDialog doc={doc()} onClose={() => {}} />));
    const dl = [...container.querySelectorAll("button")].find((b) => b.textContent?.startsWith("Download"))!;
    await act(async () => dl.click());
    expect(models.setEnabled).toHaveBeenCalledWith("zonos", true);
  });

  it("keeps the book's model and voice when they already fit, and says what will be redone otherwise", async () => {
    reader.synthesisProgress = { d1: { fraction: 0.4 } };
    act(() => root.render(<PrepareDialog doc={doc({ engine_id: "kitten", voice_id: "nl_sanne" })} onClose={() => {}} />));
    expect(container.textContent).not.toContain("prepared again");
    const button = [...container.querySelectorAll("button")].find((b) => b.textContent === "Prepare")!;
    await act(async () => button.click());
    expect(reader.updateDocumentSettingsById).not.toHaveBeenCalled();
    expect(reader.enqueueGeneration).toHaveBeenCalledWith("d1");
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
    expect(models.setEnabled).toHaveBeenCalledWith("zonos", false);
    expect(models.setEnabled).toHaveBeenLastCalledWith("zonos", true);
  });
});

describe("PrepareDialog samples and voice labels", () => {
  it("picks the bundled sample in the book's language, else English", async () => {
    const { sampleUrl } = await import("./PrepareDialog");
    expect(sampleUrl("kitten", "nl")).toMatch(/voice-samples\/kitten-nl\.opus$/);
    expect(sampleUrl("kokoro", "nl-NL")).toMatch(/voice-samples\/kokoro-en\.opus$/);
    expect(sampleUrl("zonos", "de")).toMatch(/voice-samples\/zonos-en\.opus$/);
    expect(sampleUrl("unknown", "en")).toBeNull();
  });

  it("names the language of voices that share a name", async () => {
    const { voiceOptionLabel } = await import("./PrepareDialog");
    const us = { id: "en-US_narrator_f", name: "Clara", language_label: "American English", description: "Calm, warm narrator" };
    const gb = { id: "en-GB_narrator_f", name: "Clara", language_label: "British English", description: "Calm, warm narrator" };
    const henry = { id: "en-US_narrator_m", name: "Henry", language_label: "American English", description: null };
    const all = [us, gb, henry] as never[];
    expect(voiceOptionLabel(us as never, all)).toBe("Clara (American English) — Calm, warm narrator");
    expect(voiceOptionLabel(henry as never, all)).toBe("Henry");
  });
});
