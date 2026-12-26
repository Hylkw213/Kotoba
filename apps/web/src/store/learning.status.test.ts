import { expect, it, vi } from "vitest";

const api = vi.hoisted(() => ({ putWord: vi.fn(), deleteWord: vi.fn(), getWordStatus: vi.fn(), getReference: vi.fn(async () => null), getReferenceText: vi.fn(), getChapterWords: vi.fn() }));
vi.mock("../api/learning", () => api);
import { ApiError } from "../api/client";
import { useLearningStore } from "./learning";

it("a word that could not be saved goes back, the others stay", async () => {
  useLearningStore.setState({ language: "es", statuses: { perro: "learning" } });
  let fail = (_: Error) => {};
  api.putWord.mockReturnValueOnce(new Promise((_, no) => (fail = no))).mockResolvedValue({});
  const { setStatus } = useLearningStore.getState();
  const first = setStatus("perro", "known");
  await setStatus("gato", "known");
  fail(new Error("no"));
  await expect(first).rejects.toThrow("no");
  expect(useLearningStore.getState().statuses).toEqual({ perro: "learning", gato: "known" });
});

it("a book that is opened again has the words as they are now", async () => {
  useLearningStore.setState({ docId: "d", language: "es", statuses: {} });
  api.getWordStatus.mockResolvedValue({ perro: "known" });
  await useLearningStore.getState().open("d", "es");
  expect(useLearningStore.getState().statuses).toEqual({ perro: "known" });
});

it("a dialog about one book's sentences closes with that book", async () => {
  useLearningStore.setState({ docId: "d", language: "es", dialog: { kind: "match", sentenceIds: ["s1"] } });
  await useLearningStore.getState().open("other", "es");
  expect(useLearningStore.getState().dialog).toBeNull();
});

it("the translation stays when the connection fails, and goes when there is none any more", async () => {
  vi.useFakeTimers();
  const text = { language: "en", matches: [[["s1"], ["r1"], "Hi", 1]] };
  api.getReferenceText.mockResolvedValueOnce(text);
  useLearningStore.setState({ docId: "d", language: "es" });
  const { loadReferenceText } = useLearningStore.getState();
  await loadReferenceText();
  const shown = () => useLearningStore.getState().matches.has("s1");
  expect(shown()).toBe(true);

  api.getReferenceText.mockRejectedValueOnce(new TypeError("Failed to fetch"));
  await loadReferenceText();
  expect(shown()).toBe(true);

  // Asked again by itself.
  api.getReferenceText.mockRejectedValueOnce(new ApiError(409, "not ready"));
  await vi.advanceTimersByTimeAsync(3000);
  expect(shown()).toBe(false);
  vi.useRealTimers();
});

it("an older answer does not replace a newer one", async () => {
  let late = (_: unknown) => {};
  api.getReferenceText.mockReturnValueOnce(new Promise((yes) => (late = yes))).mockResolvedValueOnce({ language: "en", matches: [[["new"], [], "", 1]] });
  useLearningStore.setState({ docId: "d", language: "es" });
  const { loadReferenceText } = useLearningStore.getState();
  const first = loadReferenceText();
  await loadReferenceText();
  late({ language: "en", matches: [[["old"], [], "", 1]] });
  await first;
  expect([...useLearningStore.getState().matches.keys()]).toEqual(["new"]);
});

it("a chapter's words are asked again when the connection failed", async () => {
  vi.useFakeTimers();
  api.getChapterWords.mockRejectedValueOnce(new TypeError("Failed to fetch")).mockResolvedValueOnce({ language: "es", lemmas: ["hola"], sentences: {} });
  useLearningStore.setState({ docId: "d", language: "es", words: {} });
  useLearningStore.getState().loadWords("ch-0");
  await vi.advanceTimersByTimeAsync(3100);
  expect(useLearningStore.getState().words["ch-0"]?.lemmas).toEqual(["hola"]);
  vi.useRealTimers();
});

it("a server that keeps failing is asked less and less often", async () => {
  vi.useFakeTimers();
  api.getChapterWords.mockReset().mockRejectedValue(new ApiError(500, "broken"));
  useLearningStore.setState({ docId: "d2", language: "es", words: {} });
  useLearningStore.getState().loadWords("ch-1");
  await vi.advanceTimersByTimeAsync(600_000);
  expect(api.getChapterWords.mock.calls.length).toBeLessThan(16);
  expect(api.getChapterWords.mock.calls.length).toBeGreaterThan(10);
  useLearningStore.setState({ docId: null });
  await vi.advanceTimersByTimeAsync(60_000);
  vi.useRealTimers();
});
