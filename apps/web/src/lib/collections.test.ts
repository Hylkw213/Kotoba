import { describe, expect, it } from "vitest";
import type { Document } from "../api/types";
import { collectionSelection, matchesShelf } from "./collections";
import { sectionsFor } from "./libraryGrouping";

const doc = (o: Partial<Document>): Document => ({ id: "x", title: "T", ...o }) as Document;

describe("matchesShelf", () => {
  const fresh = doc({ id: "a", reading_progress: null, position_sentence_id: null });
  const mid = doc({ id: "b", reading_progress: 0.4 });
  const done = doc({ id: "c", reading_progress: 0.5, finished: true });
  const nearEnd = doc({ id: "d", reading_progress: 0.995 });
  const posOnly = doc({ id: "e", reading_progress: null, position_sentence_id: "b0:s1" });
  const all = [fresh, mid, done, nearEnd, posOnly];

  it("splits books into the three smart shelves", () => {
    const ids = (s: "in-progress" | "finished" | "not-started") =>
      all.filter((d) => matchesShelf(d, s)).map((d) => d.id);
    expect(ids("in-progress")).toEqual(["b", "e"]);
    expect(ids("finished")).toEqual(["c", "d"]);
    expect(ids("not-started")).toEqual(["a"]);
  });

  it("null shows everything; c:<id> checks collection_ids", () => {
    expect(all.every((d) => matchesShelf(d, null))).toBe(true);
    const inC = doc({ collection_ids: ["k1", "k2"] });
    expect(matchesShelf(inC, collectionSelection("k2"))).toBe(true);
    expect(matchesShelf(inC, collectionSelection("k3"))).toBe(false);
    expect(matchesShelf(doc({}), collectionSelection("k3"))).toBe(false);
  });

  it("composes with grouping: filter first, then sections", () => {
    const books = [
      doc({ id: "1", title: "A", author: "X", collection_ids: ["k"] }),
      doc({ id: "2", title: "B", author: "Y" }),
      doc({ id: "3", title: "C", author: "X", collection_ids: ["k"] }),
    ];
    const sections = sectionsFor(books.filter((d) => matchesShelf(d, collectionSelection("k"))), "author");
    expect(sections.map((s) => [s.heading, s.docs.map((d) => d.id)])).toEqual([["X", ["1", "3"]]]);
  });
});
