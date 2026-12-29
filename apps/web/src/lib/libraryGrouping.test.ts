import { describe, expect, it } from "vitest";
import type { Document } from "../api/types";
import { normalizeForSearch } from "./bookSearch";
import { formatIndex, loadStoredSort, matchesLibraryQuery, sectionsFor, seriesLabel, storeSort } from "./libraryGrouping";

const d = (id: string, o: Partial<Document> = {}) => ({ id, title: id, ...o }) as Document;

describe("libraryGrouping", () => {
  it("labels series books", () => {
    expect(seriesLabel({ series: "S", series_index: 2 })).toBe("Book 2 of S");
    expect(seriesLabel({ series: "S", series_index: 1.5 })).toBe("Book 1.5 of S");
    expect(seriesLabel({ series: "S", series_index: null })).toBe("S");
    expect(seriesLabel({ series: null, series_index: 3 })).toBeNull();
    expect(formatIndex(10)).toBe("10");
  });

  it("orders series numerically, standalone books after series", () => {
    const secs = sectionsFor(
      [
        d("solo", { author: "A" }),
        d("s10", { author: "A", series: "S", series_index: 10 }),
        d("s2", { author: "A", series: "S", series_index: 2 }),
      ],
      { sort: "author" },
    );
    expect(secs).toHaveLength(1);
    expect(secs[0].docs.map((x) => x.id)).toEqual(["s2", "s10", "solo"]);
  });

  it("has the user's own order, with books it doesn't know last", () => {
    const secs = sectionsFor([d("a"), d("b"), d("c")], { sort: "custom", order: ["c", "gone", "b"] });
    expect(secs[0].docs.map((x) => x.id)).toEqual(["c", "b", "a"]);
  });

  it("series grouping puts unseriesed books last", () => {
    const secs = sectionsFor([d("x"), d("b", { series: "B" }), d("a", { series: "A" })], { sort: "series" });
    expect(secs.map((s) => s.heading)).toEqual(["A", "B", "Not in a series"]);
  });

  it("recent keeps incoming order, title sorts", () => {
    const docs = [d("b"), d("a")];
    expect(sectionsFor(docs)[0].docs.map((x) => x.id)).toEqual(["b", "a"]);
    expect(sectionsFor(docs, { sort: "title" })[0].docs.map((x) => x.id)).toEqual(["a", "b"]);
  });

  it("remembers the sort, also one from when grouping was its own choice", () => {
    localStorage.clear();
    expect(loadStoredSort()).toBe("recent");
    localStorage.setItem("library.sort", "title");
    localStorage.setItem("library.group", "author");
    expect(loadStoredSort()).toBe("author");
    localStorage.setItem("library.group", "status");
    expect(loadStoredSort()).toBe("title");
    localStorage.setItem("library.group", "series");
    storeSort("custom");
    expect(loadStoredSort()).toBe("custom");
    localStorage.setItem("library.sort", "nonsense");
    expect(loadStoredSort()).toBe("recent");
  });
});

// #283: the library search ignores accents, like the in-book search and the phone.
describe("matchesLibraryQuery", () => {
  const book = { title: "Le Café des Délices", author: "Ægir Straße", series: "Contes d'été" };
  const finds = (q: string) => matchesLibraryQuery(book, normalizeForSearch(q.trim()));

  it("ignores case and accents in title, author and series", () => {
    expect(finds("cafe")).toBe(true);
    expect(finds("CAFÉ des delices")).toBe(true);
    expect(finds("aegir")).toBe(true);
    expect(finds("strasse")).toBe(true);
    expect(finds("contes d’ete")).toBe(true);
    expect(finds("thé")).toBe(false);
  });

  it("copes with a book without author or series", () => {
    expect(matchesLibraryQuery({ title: "Résumé" }, "resume")).toBe(true);
    expect(matchesLibraryQuery({ title: "Résumé", author: null, series: null }, "x")).toBe(false);
  });
});
