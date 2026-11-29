import { describe, expect, it } from "vitest";
import type { Document } from "../api/types";
import { formatIndex, sectionsFor, seriesLabel } from "./libraryGrouping";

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
      "author",
    );
    expect(secs).toHaveLength(1);
    expect(secs[0].docs.map((x) => x.id)).toEqual(["s2", "s10", "solo"]);
  });

  it("series grouping puts unseriesed books last", () => {
    const secs = sectionsFor([d("x"), d("b", { series: "B" }), d("a", { series: "A" })], "series");
    expect(secs.map((s) => s.heading)).toEqual(["A", "B", "Not in a series"]);
  });

  it("recent keeps incoming order, title sorts", () => {
    const docs = [d("b"), d("a")];
    expect(sectionsFor(docs, "recent")[0].docs.map((x) => x.id)).toEqual(["b", "a"]);
    expect(sectionsFor(docs, "title")[0].docs.map((x) => x.id)).toEqual(["a", "b"]);
  });
});
