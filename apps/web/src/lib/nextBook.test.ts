import { expect, it } from "vitest";
import type { Document } from "../api/types";
import { nextBook } from "./nextBook";

const d = (id: string, o: Partial<Document> = {}) => ({ id, title: id, status: "ready", ...o }) as Document;
const one = d("one", { series: "S", series_index: 1 });
const two = d("two", { series: "S", series_index: 2 });
const three = d("three", { series: "S", series_index: 3 });
const other = d("other");

it("offers the first book of Read next, else the next of the series", () => {
  const docs = [three, other, two, one];
  expect(nextBook(docs, ["one", "gone", "other", "two"], one)).toBe(other);
  expect(nextBook(docs, ["one"], one)).toBe(two);
  expect(nextBook([three, d("two", { ...two, finished: true }), one], [], one)).toBe(three);
  expect(nextBook(docs, [], three)).toBeNull();
  expect(nextBook(docs, [], other)).toBeNull();
  expect(nextBook([one, d("x", { status: "extracting" })], ["x"], other)).toBeNull();
});
