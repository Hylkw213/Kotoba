import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useAudioStore } from "../store/audio";
import { currentPace, useLearningStore } from "../store/learning";
import { PaceChoice } from "./PaceChoice";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let times = "native";
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => ({ timingSourceForChunk: () => times }) }));

describe("PaceChoice", () => {
  let container: HTMLDivElement;
  let root: Root;
  beforeEach(() => {
    window.localStorage.clear();
    times = "native";
    useAudioStore.setState({ currentChunkId: "c1" });
    useLearningStore.setState({ language: "es", docId: "d1", paces: { languages: {}, books: { d1: "normal" }, before: {} } });
    container = document.createElement("div");
    root = createRoot(container);
    act(() => root.render(<PaceChoice />));
  });
  afterEach(() => act(() => root.unmount()));
  const pick = (label: string) =>
    act(() => {
      [...container.querySelectorAll("label")].find((l) => l.textContent === label)!.querySelector("input")!.click();
    });

  it("is remembered for the language, and set again for its books", () => {
    pick("Words");
    expect(currentPace(useLearningStore.getState())).toBe("word");
    expect(currentPace({ ...useLearningStore.getState(), language: "ja" })).toBe("normal");
    expect(JSON.parse(window.localStorage.getItem("reader.learning.pace")!)).toEqual({ languages: { es: "word" }, books: {}, before: {} });
    expect(container.textContent).toContain("Stops after every word");
  });

  it("says so when it can't stop between words", () => {
    times = "interpolated";
    pick("Slow");
    expect(container.textContent).toContain("can't stop between them");
  });
});
