import { describe, expect, it } from "vitest";
import type { Document } from "../api/types";
import { normalizeForSearch } from "./bookSearch";
import { formatIndex, loadStoredGroup, loadStoredSort, matchesLibraryQuery, sectionsFor, seriesLabel, storeArrangement } from "./libraryGrouping";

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
      { group: "author", sort: "title" },
    );
    expect(secs).toHaveLength(1);
    expect(secs[0].docs.map((x) => x.id)).toEqual(["s2", "s10", "solo"]);
  });

  it("series grouping puts unseriesed books last", () => {
    const secs = sectionsFor([d("x"), d("b", { series: "B" }), d("a", { series: "A" })], { group: "series" });
    expect(secs.map((s) => s.heading)).toEqual(["A", "B", "Not in a series"]);
  });

  it("recent keeps incoming order, title sorts", () => {
    const docs = [d("b"), d("a")];
    expect(sectionsFor(docs)[0].docs.map((x) => x.id)).toEqual(["b", "a"]);
    expect(sectionsFor(docs, { sort: "title" })[0].docs.map((x) => x.id)).toEqual(["a", "b"]);
  });

  const under = (secs: ReturnType<typeof sectionsFor>) => secs.map((s) => [s.heading, s.docs.map((x) => x.id)]);

  it("groups by status: being read first, then what could be next", () => {
    const docs = [d("done", { finished: true }), d("z"), d("mid", { reading_progress: 0.4 }), d("a")];
    expect(under(sectionsFor(docs, { group: "status" }))).toEqual([
      ["In progress", ["mid"]],
      ["Not started", ["z", "a"]],
      ["Finished", ["done"]],
    ]);
    expect(sectionsFor(docs, { group: "status", sort: "title" })[1].docs.map((x) => x.id)).toEqual(["a", "z"]);
  });

  it("groups by collection in their order: a book in two is under both, empty ones are left out", () => {
    const collections = [
      { shelf: "c:2" as const, name: "Trip" },
      { shelf: "c:1" as const, name: "Sci-fi" },
      { shelf: "c:3" as const, name: "Empty" },
    ];
    const docs = [d("both", { collection_ids: ["1", "2"] }), d("one", { collection_ids: ["1"] }), d("loose")];
    expect(under(sectionsFor(docs, { group: "collection", collections }))).toEqual([
      ["Trip", ["both"]],
      ["Sci-fi", ["both", "one"]],
      ["Not in a collection", ["loose"]],
    ]);
  });

  it("keeps a grouping that was stored as a sort", () => {
    localStorage.clear();
    localStorage.setItem("library.sort", "author");
    expect([loadStoredSort(), loadStoredGroup()]).toEqual(["title", "author"]);
    storeArrangement("recent", "none");
    expect([loadStoredSort(), loadStoredGroup()]).toEqual(["recent", "none"]);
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
