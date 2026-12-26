import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { useLearningStore } from "../../store/learning";
import { useReaderStore } from "../../store/reader";
import { createPlayerRuntime, type PlayerRuntime } from "../playerRuntime";
import { pause, saySlowly, seekToSentence } from "../playerActions";
import { useLearnerListening } from "./useLearnerListening";

vi.mock("../stopTimes", () => ({ wantStops: vi.fn() }));

/** Plays on with the (fake) clock, and writes down what it is told. */
class Voice {
  at = 0;
  since = Date.now();
  playbackRate = 1;
  state = "playing";
  log: string[] = [];
  getState = () => this.state;
  now = () => this.at + (this.state === "playing" ? ((Date.now() - this.since) / 1000) * this.playbackRate : 0);
  chunk = "k";
  currentPosition = () => {
    // On into the next part of the audio, as the real one does.
    if (this.chunk === "k" && this.now() >= 5) {
      this.at = this.now() - 5;
      this.since = Date.now();
      this.chunk = "k2";
    }
    return { chunkId: this.chunk, offsetS: this.now() };
  };
  private from(at: number) {
    this.at = at;
    this.since = Date.now();
  }
  setPlaybackRate = (rate: number) => {
    this.from(this.now());
    this.playbackRate = rate;
    this.log.push(`rate ${rate}`);
  };
  pause = () => {
    this.from(this.now());
    this.state = "paused";
    this.log.push(`pause ${this.at.toFixed(1)}`);
  };
  play = () => {
    this.from(this.at);
    this.state = "playing";
    this.log.push(`play ${this.at.toFixed(1)}`);
  };
  seekToChunk = (chunk: string, at: number) => {
    this.chunk = chunk;
    this.from(at);
  };
}

const text = "Uno grande gato negro duerme.";
const said = ["Uno", "grande", "gato", "negro", "duerme."];
const words = said.map((w, i) => ({ w, s: i, e: i + 0.9, char_start: text.indexOf(w), char_end: text.indexOf(w) + w.length, stop: i + 0.9 }));
let root: ReturnType<typeof createRoot>;
let rt: PlayerRuntime;
let voice: Voice;
const before = useLearningStore.getState();
const press = (how: "slow" | "words") => {
  useLearningStore.getState().setTurtle({ sentenceId: "s1", how, pauseAfter: false });
  voice.seekToChunk("k", 0);
};
const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(async () => {
  vi.useFakeTimers();
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const sentence = { id: "s1", char_start: 0, char_end: text.length };
  useReaderStore.setState({
    chunks: [
      { id: "k", index: 0, text, char_start: 0, char_end: text.length, sentence_ids: ["s1"] },
      { id: "k2", index: 1, text, char_start: 100, char_end: 100 + text.length, sentence_ids: ["s2"] },
    ] as never,
    text: { chapters: [], blocks: [{ id: "b", text, char_start: 0, char_end: text.length, chapter_id: "c", sentences: [sentence] }, { id: "b2", text, char_start: 100, char_end: 100 + text.length, chapter_id: "c", sentences: [{ id: "s2", char_start: 100, char_end: 100 + text.length }] }] } as never,
    currentDoc: { id: "d", speed: 1 } as never,
  });
  for (const k of ["k", "k2"]) decodedChunks.set(k, { buffer: new ArrayBuffer(0), words, timingSource: "native", durationS: 5 });
  useLearningStore.setState({ language: "es", turtle: null });
  voice = new Voice();
  rt = { ...createPlayerRuntime(), engine: voice as never };
  const Host = () => (useLearnerListening(rt), null);
  root = createRoot(document.createElement("div"));
  await act(async () => root.render(<Host />));
});
afterEach(() => {
  act(() => root.unmount());
  decodedChunks.clear();
  useLearningStore.setState(before, true);
  vi.useRealTimers();
});

it("the turtle stops after each word, at its own speed from the first sound", async () => {
  press("words");
  expect(voice.log).toEqual(["rate 0.75"]);
  await pass(1400);
  expect(voice.log).toEqual(["rate 0.75", "pause 0.9"]);
  await pass(1200);
  expect(voice.log.slice(2)).toEqual(["play 0.9"]);
});

it("a press right before a stop leaves no stop behind", async () => {
  // Whatever the moment: the stop is planned up to 75 ms ahead.
  for (let ms = 1150; ms <= 1270; ms += 10) {
    useLearningStore.getState().setTurtle(null);
    rt.gap = null;
    voice.state = "playing";
    press("words");
    await pass(ms);
    voice.log = [];
    if (voice.state === "paused") break;
    press("words");
    await pass(900);
    expect(voice.log, `pressed after ${ms} ms`).toEqual([]);
    expect(voice.now()).toBeCloseTo(0.9 * 0.75, 1);
  }
});

it("going back by hand right before a stop leaves none behind either", async () => {
  press("words");
  await pass(1190);
  voice.log = [];
  voice.seekToChunk("k", 0);
  await pass(900);
  expect(voice.log).toEqual([]);
});

it("keeps its speed when the book's is changed meanwhile", async () => {
  press("slow");
  // As usePlaybackEngine does for every change of the book's speed.
  useReaderStore.setState({ currentDoc: { id: "d", speed: 1.5 } as never });
  voice.setPlaybackRate(1.5);
  await pass(300);
  expect(voice.playbackRate).toBeLessThan(1);
  useLearningStore.getState().setTurtle(null);
  await pass(300);
  expect(voice.playbackRate).toBe(1.5);
});

const modes = (patch: object) => useLearningStore.setState({ prefs: { ...before.prefs, ...patch } });

it("Pause in the silence before a repeat does not lose the repeat", async () => {
  modes({ repeat: "2", pauseAfter: "2" });
  await pass(5500);
  expect(voice.state).toBe("paused");
  act(() => pause(rt));
  await pass(5000);
  act(() => voice.play());
  await pass(200);
  expect(voice.chunk).toBe("k");
  expect(voice.now()).toBeLessThan(1);
});

it("a skip in the silence before a repeat stays where it went", async () => {
  modes({ repeat: "2", pauseAfter: "2" });
  await pass(5500);
  voice.seekToChunk("k2", 2);
  await pass(2500);
  expect(voice.chunk).toBe("k2");
});

it("the turtle lets go when its sentence is never reached", async () => {
  press("slow");
  voice.seekToChunk("k2", 1);
  await pass(1500);
  expect(useLearningStore.getState().turtle).toBeNull();
  expect(voice.playbackRate).toBe(1);
});

it("pauses after a sentence also when the timer comes late, in the next part", async () => {
  modes({ pauseAfter: "2" });
  await pass(4930);
  const real = Date.now;
  vi.spyOn(Date, "now").mockImplementation(() => real() + 80);
  await pass(200);
  expect(voice.state).toBe("paused");
  vi.mocked(Date.now).mockRestore();
});

it("a pace's speed stays in Learning: elsewhere the book has its own again", async () => {
  const updateSettings = vi.fn(async (patch: { speed?: number }) => {
    useReaderStore.setState((s) => ({ currentDoc: { ...s.currentDoc, ...patch } as never }));
  });
  const real = useReaderStore.getState().updateSettings;
  useReaderStore.setState({ updateSettings: updateSettings as never, currentDoc: { id: "d", speed: 1.1 } as never });
  const speed = () => useReaderStore.getState().currentDoc?.speed;
  const learning = useLearningStore.getState();
  await act(async () => useLearningStore.setState({ docId: "d", language: "es" }));
  await act(async () => learning.setPace("es", "slow"));
  expect(speed()).toBe(0.8);
  await act(async () => learning.setPace("es", "relaxed"));
  expect(speed()).toBe(0.9);
  await act(async () => useLearningStore.setState({ language: null }));
  expect(speed()).toBe(1.1);
  await act(async () => useLearningStore.setState({ language: "es" }));
  expect(speed()).toBe(0.9);
  // Moved by hand: that is the user's.
  await act(async () => updateSettings({ speed: 1.4 }));
  await act(async () => useLearningStore.setState({ language: null }));
  expect(speed()).toBe(1.4);
  useReaderStore.setState({ updateSettings: real });
});

it("pressing the turtle again and again goes between slowly and word by word", async () => {
  useAudioStore.setState({ currentSentenceId: "s1" });
  voice.seekToChunk("k", 2);
  const how = [];
  for (let i = 0; i < 4; i++) {
    act(() => saySlowly(rt));
    how.push(useLearningStore.getState().turtle?.how);
    await pass(400);
  }
  expect(how).toEqual(["slow", "words", "slow", "words"]);
});

const seen = () => voice.log.filter((l) => l.startsWith("play"));

it("a pause set to Off, or shorter, while it is quiet counts at once", async () => {
  modes({ pauseAfter: "5" });
  await pass(5500);
  expect(voice.state).toBe("paused");
  act(() => useLearningStore.getState().setPrefs({ pauseAfter: "2" }));
  await pass(1000);
  expect(voice.state).toBe("paused");
  act(() => useLearningStore.getState().setPrefs({ pauseAfter: "off" }));
  await pass(20);
  expect(voice.state).toBe("playing");
});

it("a book that isn't learned with any more reads on at once", async () => {
  useLearningStore.getState().setPrefs({ pauseAfter: "5" });
  await pass(5400);
  expect(voice.state).toBe("paused");
  act(() => useLearningStore.setState({ language: null }));
  await pass(50);
  expect(voice.state).toBe("playing");
});

it("a pause set to 'Until I press Play' while it is quiet stays paused", async () => {
  modes({ pauseAfter: "2" });
  await pass(5500);
  act(() => useLearningStore.getState().setPrefs({ pauseAfter: "wait" }));
  await pass(9000);
  expect([voice.state, seen(), rt.gap]).toEqual(["paused", [], null]);
});

it("the pace's own pause can be turned off", async () => {
  modes({ pauseAfter: "none" });
  useLearningStore.setState({ paces: { languages: { es: "relaxed" }, books: {}, before: {} } });
  await pass(5500);
  expect([voice.state, voice.currentPosition().chunkId]).toEqual(["playing", "k2"]);
});

it("a sentence started again by hand is said as often as asked again", async () => {
  modes({ repeat: "2" });
  await pass(5500);
  expect([voice.chunk, voice.now() < 1]).toEqual(["k", true]); // the second time
  act(() => seekToSentence(rt, "s1"));
  await pass(5200);
  expect(voice.chunk).toBe("k");
});

it("the last sentence of the book is said as often as asked", async () => {
  modes({ repeat: "2" });
  voice.seekToChunk("k2", 0);
  await pass(4940); // the last word is over at 4.9; the browser ends just before 5
  expect([voice.chunk, voice.now() < 1]).toEqual(["k2", true]);
});

it("going past the part that is repeated stops the repeating; reading on into it doesn't", async () => {
  useLearningStore.getState().setLoop({ start: "s1", end: "s1" });
  await pass(12000);
  expect([voice.chunk, useLearningStore.getState().loop]).toEqual(["k", { start: "s1", end: "s1" }]);
  act(() => seekToSentence(rt, "s2"));
  await pass(300);
  expect([voice.chunk, useLearningStore.getState().loop]).toEqual(["k2", null]);
});

it("a translation too long to read out is skipped, and the mode stays on", async () => {
  const ask = vi.fn(async () => new Response("no", { status: 422 }));
  vi.stubGlobal("fetch", ask);
  const match = (words: string) => new Map([["s1", [["s1"], ["r1"], words, 1]]]) as never;
  useLearningStore.setState({
    text: { language: "en" } as never,
    matches: match("A ".repeat(1500)),
    prefs: { ...useLearningStore.getState().prefs, bilingual: true },
  });
  await pass(5200);
  expect(ask).not.toHaveBeenCalled();
  expect(useLearningStore.getState().prefs.bilingual).toBe(true);

  useLearningStore.setState({ matches: match("A ".repeat(600)) });
  voice.seekToChunk("k", 0);
  await pass(2000);
  expect(ask).toHaveBeenCalledTimes(1);
  vi.unstubAllGlobals();
});

it("a translation still being made does not speak after Pause, nor over what is played next", async () => {
  let made = (_: unknown) => {};
  const said: string[] = [];
  vi.stubGlobal("fetch", () => new Promise((r) => (made = r)));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:clip", revokeObjectURL: () => {} }));
  vi.stubGlobal("Audio", class { constructor(url: string) { said.push(url); } play = async () => {}; pause = () => {}; }); // prettier-ignore
  useLearningStore.setState({
    prefs: { ...useLearningStore.getState().prefs, bilingual: true },
    text: { language: "en" } as never,
    matches: new Map([["s1", [["s1"], ["t1"], "One big black cat sleeps."]]]) as never,
  });
  await pass(5000);
  expect(voice.state).toBe("paused"); // waits for the clip
  // Not wanted any more: on at once.
  await act(async () => useLearningStore.getState().setPrefs({ bilingual: false }));
  await pass(100);
  expect(voice.state).toBe("playing");
  voice.seekToChunk("k", 0);
  rt.moves += 1;
  await act(async () => useLearningStore.getState().setPrefs({ bilingual: true }));
  await pass(5000);
  expect(voice.state).toBe("paused");
  await act(async () => pause(rt));
  made({ ok: true, blob: async () => new Blob() });
  await pass(300);
  expect(said).toEqual([]);
  expect(voice.state).toBe("paused");
  vi.unstubAllGlobals();
});
