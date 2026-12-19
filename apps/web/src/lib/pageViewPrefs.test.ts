import { beforeEach, describe, expect, it } from "vitest";
import { loadPagesZoom, loadPdfView, storePagesZoom, storePdfView } from "./pageViewPrefs";

describe("Pages view preferences", () => {
  beforeEach(() => localStorage.clear());

  it("remembers the view per book", () => {
    expect(loadPdfView("a")).toBe("text");
    storePdfView("a", "pages");
    storePdfView("b", "pages");
    storePdfView("a", "pages");
    expect([loadPdfView("a"), loadPdfView("b"), loadPdfView("c")]).toEqual(["pages", "pages", "text"]);
    storePdfView("a", "text");
    expect([loadPdfView("a"), loadPdfView("b")]).toEqual(["text", "pages"]);
  });

  it("forgets the oldest books instead of growing forever", () => {
    for (let i = 0; i < 510; i++) storePdfView(`d${i}`, "pages");
    expect(loadPdfView("d0")).toBe("text");
    expect(loadPdfView("d509")).toBe("pages");
  });

  it("survives damaged values", () => {
    localStorage.setItem("reader.pagesViewBooks", "{");
    localStorage.setItem("reader.pagesZoom", "big");
    expect(loadPdfView("a")).toBe("text");
    expect(loadPagesZoom()).toBe(1);
    storePagesZoom(1.5);
    expect(loadPagesZoom()).toBe(1.5);
    localStorage.setItem("reader.pagesZoom", "900");
    expect(loadPagesZoom()).toBe(4);
  });
});
