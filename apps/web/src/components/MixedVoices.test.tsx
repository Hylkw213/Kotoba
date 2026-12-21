import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const apiMock = vi.hoisted(() => ({ getMixedVoices: vi.fn(), setOneVoice: vi.fn(), setVoiceRange: vi.fn() }));
vi.mock("../api/client", () => apiMock);
const player = vi.hoisted(() => ({ reloadAudio: vi.fn(), setEngineVoice: vi.fn(async () => {}) }));
vi.mock("../player/PlayerContext", () => ({ usePlayerOptional: () => player }));

import { computeClock } from "../player/clock";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { MixedVoices, partStarts } from "./MixedVoices";

const seg = (voice_id: string, first_index: number, end_index: number, to_make = 0) => ({
  engine_id: "kokoro", voice_id, first_index, end_index, to_make, parts: end_index - first_index,
  first_chunk_id: `c${first_index}`, last_chunk_id: `c${end_index - 1}`,
});
const mix = (...segments: ReturnType<typeof seg>[]) => ({
  kept: [], total_parts: 10, segments, waiting: [] as number[], mix_id: segments.length > 1 ? "m" : null, remake_parts: 0, remake_seconds: 0,
});
const engines = [{
  id: "kokoro", display_name: "Kokoro", availability: "ready",
  voices: [{ id: "a", name: "Heart" }, { id: "b", name: "Nova" }],
}, {
  id: "kitten", display_name: "Kitten TTS", availability: "ready", voices: [{ id: "k", name: "Grace" }],
}] as never;
const names: Record<string, string> = { a: "Heart", b: "Nova" };

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.clearAllMocks();
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

async function render(m: unknown): Promise<void> {
  apiMock.getMixedVoices.mockResolvedValue(m);
  await act(async () =>
    root.render(<MixedVoices docId="d" voiceKey="kokoro|a" voiceName={(_e, v) => names[v] ?? v} engines={engines} />),
  );
}
async function choose(row: number, value: string): Promise<void> {
  const select = host.querySelectorAll("select")[row];
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

it("is closed at first and names each stretch", async () => {
  await render(mix(seg("b", 0, 4), seg("gone", 4, 6), seg("a", 6, 10)));
  expect(host.querySelector("details")!.open).toBe(false);
  expect([...host.querySelectorAll("select")].map((s) => s.selectedOptions[0].text)).toEqual(["Nova", "Deleted voice", "Heart"]);
  expect(host.querySelectorAll("li button")).toHaveLength(2); // not for the book's own voice
});

it("gives an earlier stretch another voice, and the book itself from the last one", async () => {
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  apiMock.setVoiceRange.mockResolvedValue(mix(seg("a", 0, 10)));
  await choose(0, "kokoro|a");
  expect(apiMock.setVoiceRange).toHaveBeenCalledWith("d", expect.objectContaining({ first_chunk_id: "c0", last_chunk_id: "c3" }), {
    engine_id: "kokoro", voice_id: "a",
  });
  expect(player.reloadAudio).toHaveBeenCalled();
  expect(host.textContent).toBe(""); // one voice again
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  await act(async () => root.render(null));
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  await choose(1, "kokoro|b");
  expect(player.setEngineVoice).toHaveBeenCalledWith("kokoro", "b", "c4");
});

it("says so when a change fails", async () => {
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  apiMock.setVoiceRange.mockRejectedValue(new Error("no"));
  await act(async () => host.querySelector<HTMLButtonElement>("li button")!.click());
  expect(host.querySelector('[role="alert"]')!.textContent).toContain("didn't work");
});

it("says why parts couldn't be made, as its own sentence", async () => {
  await render({ ...mix(seg("b", 0, 4), seg("a", 4, 10)), error: "The voice for these parts was deleted." });
  expect(host.querySelector('[role="alert"]')!.textContent).toBe(
    "Some parts couldn't be made and keep their old voice. The voice for these parts was deleted.",
  );
});

it("offers only voices of the book's own engine", async () => {
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  for (const select of host.querySelectorAll("select")) {
    expect([...select.options].map((o) => o.text)).toEqual(["Heart", "Nova"]);
  }
});

it("shows the same times as the player bar", () => {
  const known = [3, null, 5, ...Array.from({ length: 25 }, (_, i) => 2 + i / 10), null];
  for (const durations of [known, known.slice(0, 5), undefined]) {
    const n = durations?.length ?? 12;
    const starts = partStarts(900, 1.25, n, durations);
    for (let i = 0; i < n; i++) expect(starts[i]).toBeCloseTo(computeClock(900, 1.25, i, n, 0, durations).elapsedEstimateS, 6);
    expect(starts[n]).toBeCloseTo(computeClock(900, 1.25, 0, n, 0, durations).totalEstimateS, 6);
  }
});

it("lists hundreds of stretches a bit at a time", async () => {
  await render({ ...mix(...Array.from({ length: 120 }, (_, i) => seg(i % 2 ? "b" : "a", i, i + 1))), total_parts: 120 });
  expect(host.querySelectorAll("select")).toHaveLength(50);
  await act(async () => [...host.querySelectorAll("button")].find((b) => b.textContent!.startsWith("Show more"))!.click());
  expect(host.querySelectorAll("select")).toHaveLength(100);
  expect(host.querySelector(".voice-timeline-bar")!.children).toHaveLength(120);
});

it("plays new audio once the parts coming up are made, not only after the whole book", async () => {
  vi.useFakeTimers();
  useReaderStore.setState({ currentDoc: { id: "d", total_words: 0, speed: 1 } as never, chunks: Array.from({ length: 10 }, (_, i) => ({ id: `c${i}` })) as never });
  useAudioStore.setState({ currentChunkId: "c2" });
  const step = async (waiting: number[]) => {
    apiMock.getMixedVoices.mockResolvedValue({ ...mix(seg("b", 0, 10, waiting.length)), waiting });
    await act(async () => vi.advanceTimersByTimeAsync(1500));
    return player.reloadAudio.mock.calls.length;
  };
  try {
    await render({ ...mix(seg("b", 0, 10, 4)), waiting: [3, 4, 8, 9] });
    expect(await step([4, 8, 9])).toBe(0);
    expect(await step([8, 9])).toBe(1);
    expect(await step([9])).toBe(1); // too far ahead to have been fetched
    expect(await step([])).toBe(2);
  } finally {
    vi.useRealTimers();
    useReaderStore.setState({ currentDoc: null, chunks: [] });
  }
});

const button = (text: string) => [...host.querySelectorAll("button")].find((b) => b.textContent === text)!;

it("shows nothing for a book in one voice", async () => {
  await render(mix(seg("a", 0, 10)));
  expect(host.textContent).toBe("");
});

it("asks before going back to one voice when parts must be made again", async () => {
  await render({ ...mix(seg("b", 0, 4), seg("a", 4, 10)), remake_parts: 4, remake_seconds: 780 });
  apiMock.setOneVoice.mockResolvedValue(mix(seg("a", 0, 10)));
  await act(async () => button("Use Heart for the whole book").click());
  expect(apiMock.setOneVoice).not.toHaveBeenCalled();
  expect(host.textContent).toContain("4 parts have to be made again in Heart (13 min of audio)");
  await act(async () => button("Cancel").click());
  await act(async () => button("Use Heart for the whole book").click());
  await act(async () => button("Use Heart").click());
  expect(apiMock.setOneVoice).toHaveBeenCalledWith("d");
  expect(player.reloadAudio).toHaveBeenCalled();
  expect(host.textContent).toBe("");
});

it("goes back to one voice at once when all of it is still there", async () => {
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  apiMock.setOneVoice.mockResolvedValue(mix(seg("a", 0, 10)));
  await act(async () => button("Use Heart for the whole book").click());
  expect(apiMock.setOneVoice).toHaveBeenCalledWith("d");
});
