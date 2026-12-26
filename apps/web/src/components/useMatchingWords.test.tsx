import { act } from "react";
import { createRoot } from "react-dom/client";
import { useRef } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { Match } from "../api/learning";
import { useAudioStore } from "../store/audio";
import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";

const api = vi.hoisted(() => ({ matchWords: vi.fn() }));
vi.mock("../api/learning", () => api);
import { useMatchingWords } from "./useMatchingWords";

const lit = new Map<string, { ranges: Range[] }>();
const shown = (name: string) => (lit.get(name)?.ranges ?? []).map(String);
function Page({ on }: { on: boolean }) {
  const col = useRef<HTMLDivElement>(null);
  useMatchingWords(col, on);
  return (
    <div ref={col}>
      <span className="sentence" data-sentence-id="s1">El perro.</span>
      <span className="reference-sentence" data-match="s1">The dog.</span>
    </div>
  );
}

const match: Match = [["s1"], ["r1"], "The dog.", 1];
let root: ReturnType<typeof createRoot>;
const frame = () => act(async () => void (await new Promise((r) => setTimeout(r, 40))));

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("CSS", { highlights: lit });
  vi.stubGlobal("Highlight", class { ranges: Range[]; constructor(...r: Range[]) { this.ranges = r; } });
  useLearningStore.setState({
    language: "es", matches: new Map([["s1", match]]), text: { language: "en" } as never,
    words: { c1: { language: "es", lemmas: ["el", "perro"], sentences: { s1: [[0, 2, 0, null], [3, 8, 1, null]] } } },
  });
  useReaderStore.setState({
    chunks: [{ id: "k1", char_start: 0, char_end: 9, sentence_ids: ["s1"] }] as never,
    text: { blocks: [{ text: "El perro.", char_start: 0, char_end: 9, chapter_id: "c1", sentences: [{ id: "s1", char_start: 0, char_end: 9 }] }] } as never,
  });
  root = createRoot(document.body.appendChild(document.createElement("div")));
});
afterEach(() => {
  act(() => root.unmount());
  vi.unstubAllGlobals();
  for (const name of ["caretPositionFromPoint", "elementFromPoint"]) delete (document as unknown as Record<string, unknown>)[name];
  document.body.innerHTML = "";
  lit.clear();
});

/** The mouse at letter `offset` of an element. */
async function point(selector: string, offset: number) {
  const el = document.querySelector(selector)!;
  const doc = document as unknown as Record<string, unknown>;
  doc.caretPositionFromPoint = () => ({ offsetNode: el.firstChild, offset });
  doc.elementFromPoint = () => el;
  act(() => void el.dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientX: 1, clientY: 1 })));
  await frame();
  await frame();
}

it("lights up the word under the mouse in the other language, both ways", async () => {
  api.matchWords.mockResolvedValue([[[3, 4, 7, 1]]]);
  await act(async () => root.render(<Page on />));
  await point(".sentence", 5);
  expect(shown("match-word")).toEqual(["dog"]);
  await point(".reference-sentence", 5);
  expect(shown("match-word")).toEqual(["perro", "dog"]);
  await point(".sentence", 1);
  expect(shown("match-word")).toEqual([]);
  // Found once, not again for every word.
  expect(api.matchWords).toHaveBeenCalledTimes(1);
  act(() => root.render(<Page on={false} />));
  expect(lit.size).toBe(0);
});

it("leaves the translation's words alone while the book is read", async () => {
  api.matchWords.mockClear();
  await act(async () => root.render(<Page on />));
  act(() => useAudioStore.setState({ playbackState: "playing", currentSentenceId: "s1", currentChunkId: "k1", currentWordIndex: 1 }));
  await frame();
  expect(lit.size).toBe(0);
  expect(api.matchWords).not.toHaveBeenCalled();
});

it("asks again after a failure, a while later", async () => {
  api.matchWords.mockReset().mockRejectedValueOnce(new Error("busy")).mockResolvedValue([[[3, 4, 7, 1]]]);
  await act(async () => root.render(<Page on />));
  const words = useLearningStore.getState().words.c1!;
  useLearningStore.setState({ words: { c1: { ...words } } });
  vi.useFakeTimers({ toFake: ["setTimeout"], shouldAdvanceTime: true });
  await point(".sentence", 5);
  await point(".sentence", 6);
  expect(api.matchWords).toHaveBeenCalledTimes(1);
  await act(() => vi.advanceTimersByTimeAsync(5100));
  vi.useRealTimers();
  await point(".sentence", 5);
  expect(shown("match-word")).toEqual(["dog"]);
});
