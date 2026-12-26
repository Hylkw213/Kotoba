import { beforeEach, expect, it, vi } from "vitest";
import { useLearningStore } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { navigateToDoc, parseDocIdFromHash } from "./navigate";

beforeEach(() => {
  window.location.hash = "";
  useReaderStore.setState({ ensureOpen: vi.fn(async () => {}) });
});

it("opens a book, and again when it is the open one", () => {
  navigateToDoc("d 1");
  expect(window.location.hash).toBe("#/doc/d%201");
  expect(parseDocIdFromHash(window.location.hash)).toBe("d 1");
  expect(useReaderStore.getState().ensureOpen).not.toHaveBeenCalled();
  navigateToDoc("d 1");
  expect(useReaderStore.getState().ensureOpen).toHaveBeenCalledWith("d 1");
});

it("opens a book at a saved word's place, only that time", () => {
  navigateToDoc("d1", "s5");
  expect(useLearningStore.getState().place).toEqual({ docId: "d1", sentenceId: "s5" });
  navigateToDoc("d1");
  expect(useLearningStore.getState().place).toBeNull();
});

it("a damaged link is no book", () => {
  expect(parseDocIdFromHash("#/doc/%E0%A4%A")).toBeNull();
});
