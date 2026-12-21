import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const apiMock = vi.hoisted(() => ({ getMixedVoices: vi.fn(), setMixedVoices: vi.fn(), setVoiceRange: vi.fn() }));
vi.mock("../api/client", () => apiMock);
const player = vi.hoisted(() => ({ reloadAudio: vi.fn(), setEngineVoice: vi.fn(async () => {}) }));
vi.mock("../player/PlayerContext", () => ({ usePlayerOptional: () => player }));

import { MixedVoices } from "./MixedVoices";

const seg = (voice_id: string, first_index: number, end_index: number, to_make = 0) => ({
  engine_id: "kokoro", voice_id, first_index, end_index, to_make, parts: end_index - first_index,
  first_chunk_id: `c${first_index}`, last_chunk_id: `c${end_index - 1}`,
});
const mix = (...segments: ReturnType<typeof seg>[]) => ({ enabled: true, kept: [], total_parts: 10, segments });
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
  await choose(0, "kokoro|b");
  expect(player.setEngineVoice).toHaveBeenCalledWith("kokoro", "b", "c0");
});

it("says so when a change fails", async () => {
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  apiMock.setVoiceRange.mockRejectedValue(new Error("no"));
  await act(async () => host.querySelector<HTMLButtonElement>("li button")!.click());
  expect(host.querySelector('[role="alert"]')!.textContent).toContain("didn't work");
});

it("offers only voices of the book's own engine", async () => {
  await render(mix(seg("b", 0, 4), seg("a", 4, 10)));
  for (const select of host.querySelectorAll("select")) {
    expect([...select.options].map((o) => o.text)).toEqual(["Heart", "Nova"]);
  }
});
