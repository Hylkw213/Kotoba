import { afterEach, expect, it, vi } from "vitest";
import { decodedChunks, useAudioStore } from "../store/audio";

vi.mock("./playerRuntime", () => ({ getChunks: () => [{ id: "c1" }, { id: "c2" }], getDoc: () => ({ id: "d" }) }));
import { wantStops } from "./stopTimes";

const word = { w: "hola", s: 0, e: 0.4, char_start: 0, char_end: 4 };
const entry = () => ({ buffer: new ArrayBuffer(0), words: [word], timingSource: "interpolated" as const, durationS: 1 });

afterEach(() => {
  vi.unstubAllGlobals();
  decodedChunks.clear();
});

it("gives the chunk at the playhead and then the next one their stops, once", async () => {
  useAudioStore.setState({ settingsKey: { e: "kokoro", v: "v", s: "1.0" } });
  decodedChunks.set("c1", entry());
  decodedChunks.set("c2", entry());
  const asked = vi.fn(async (_url: string) => new Response(JSON.stringify({ words: [{ ...word, stop: 0.5 }], timing_source: "native" })));
  vi.stubGlobal("fetch", asked);
  for (let i = 0; i < 3; i++) await wantStops("c1");
  expect(asked.mock.calls.map(([u]) => u.match(/audio\/(c\d)\.json.*stops=1/)?.[1])).toEqual(["c1", "c2"]);
  expect(decodedChunks.get("c1")).toMatchObject({ timingSource: "native", words: [{ stop: 0.5 }] });
});

it("keeps the times there are when it fails, and doesn't keep asking", async () => {
  decodedChunks.set("c1", entry());
  const asked = vi.fn(async () => new Response("", { status: 500 }));
  vi.stubGlobal("fetch", asked);
  await wantStops("c1");
  await wantStops("c1");
  expect(asked).toHaveBeenCalledTimes(1);
  expect(decodedChunks.get("c1")?.words).toEqual([word]);
});
