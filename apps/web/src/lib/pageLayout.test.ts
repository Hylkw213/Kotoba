import { describe, expect, it } from "vitest";
import type { DocumentText, SentencePositions } from "../api/types";
import {
  layoutPages,
  nextZoom,
  PAGE_GAP,
  PAGE_PADDING,
  pageAt,
  pagesNear,
  placeOfSentence,
  rectsByPage,
  sentenceAtSpot,
  spotAt,
  yOfSpot,
} from "./pageLayout";

const block = (id: string, page: number, n: number) => ({
  id,
  page,
  chapter_id: "c",
  sentences: Array.from({ length: n }, (_, i) => ({ id: `${id}:s${i}`, block_id: id, char_start: 0, char_end: 1 })),
});
const text = { blocks: [block("b0", 0, 2), block("img", 0, 0), block("b1", 1, 1), block("b2", 3, 1)] } as unknown as DocumentText;
const positions: SentencePositions = {
  version: 1,
  pages: [[100, 200], [100, 200], [100, 200], [200, 100]],
  sentences: {
    "b0:s0": [[0, 10, 20, 90, 40]],
    // over the page break
    "b0:s1": [[0, 10, 180, 90, 190], [1, 10, 20, 50, 30]],
    "b1:s0": [[1, 10, 100, 90, 120]],
    "b2:s0": [[3, 20, 10, 180, 20]],
  },
};

describe("page layout", () => {
  it("fits every page to the width and stacks them", () => {
    const l = layoutPages([[100, 200], [200, 100]], 548, 1);
    expect(l.pageWidth).toBe(500);
    expect(l.pages).toEqual([
      { top: PAGE_PADDING, height: 1000 },
      { top: PAGE_PADDING + 1000 + PAGE_GAP, height: 250 },
    ]);
    expect(l.height).toBe(PAGE_PADDING + 1000 + PAGE_GAP + 250 + PAGE_PADDING);
    expect(layoutPages([[100, 200]], 548, 2).pageWidth).toBe(1000);
    expect(layoutPages([], 548, 1).height).toBe(0);
  });

  it("finds the pages near the viewport", () => {
    const l = layoutPages(Array.from({ length: 500 }, () => [100, 200] as const), 548, 1);
    expect(pageAt(l, -50)).toBe(0);
    expect(pageAt(l, l.pages[7].top)).toBe(7);
    expect(pageAt(l, l.pages[7].top - 1)).toBe(6);
    expect(pageAt(l, l.height + 999)).toBe(499);
    expect(pagesNear(l, l.pages[200].top + 100, 800, 300)).toEqual([199, 201]);
  });

  it("keeps a spot through a zoom", () => {
    const sizes = [[100, 200], [100, 200], [100, 200]] as const;
    const small = layoutPages(sizes, 548, 1);
    const big = layoutPages(sizes, 548, 2);
    const spot = spotAt(small, small.pages[1].top + 250);
    expect(spot).toEqual({ page: 1, fraction: 0.25 });
    expect(yOfSpot(big, spot)).toBe(big.pages[1].top + 500);
  });

  it("steps the zoom from any value, and stops at the ends", () => {
    expect(nextZoom(1, 1)).toBe(1.25);
    expect(nextZoom(1.1, 1)).toBe(1.25);
    expect(nextZoom(1.1, -1)).toBe(1);
    expect(nextZoom(4, 1)).toBe(4);
    expect(nextZoom(0.25, -1)).toBe(0.25);
  });
});

describe("sentences on pages", () => {
  const byPage = rectsByPage(positions);

  it("gives rectangles as fractions of their own page", () => {
    expect(byPage.get(0)?.[0]).toEqual({ sentenceId: "b0:s0", x: 0.1, y: 0.1, w: 0.8, h: 0.1 });
    expect(byPage.get(1)?.map((r) => r.sentenceId)).toEqual(["b0:s1", "b1:s0"]);
    expect(byPage.get(3)?.[0]).toMatchObject({ x: 0.1, y: 0.1, w: 0.8, h: 0.1 });
    expect(rectsByPage({ version: 1, pages: [], sentences: { "b0:s0": [[0, 1, 1, 2, 2]] } }).size).toBe(0);
  });

  it("finds where a sentence starts, or at least its page", () => {
    expect(placeOfSentence(text, byPage, positions, "b0:s1")).toMatchObject({ page: 0, rect: { y: 0.9 } });
    const none = { version: 1, pages: [], sentences: {} };
    expect(placeOfSentence(text, new Map(), none, "b2:s0")).toEqual({ page: 3, rect: null });
    expect(placeOfSentence(text, new Map(), none, "gone")).toBeNull();
  });

  it("tells which sentence is at the top of the screen", () => {
    expect(sentenceAtSpot(text, byPage, { page: 0, fraction: 0 })).toBe("b0:s0");
    // halfway through a sentence: still that one
    expect(sentenceAtSpot(text, byPage, { page: 0, fraction: 0.15 })).toBe("b0:s0");
    expect(sentenceAtSpot(text, byPage, { page: 0, fraction: 0.5 })).toBe("b0:s1");
    expect(sentenceAtSpot(text, byPage, { page: 1, fraction: 0.3 })).toBe("b1:s0");
    // below the last text of a page, and on a page without any: what comes next
    expect(sentenceAtSpot(text, byPage, { page: 1, fraction: 0.9 })).toBe("b2:s0");
    expect(sentenceAtSpot(text, byPage, { page: 2, fraction: 0 })).toBe("b2:s0");
    // without rectangles: by page
    expect(sentenceAtSpot(text, new Map(), { page: 1, fraction: 0.9 })).toBe("b1:s0");
    // past the end of the text
    expect(sentenceAtSpot(text, byPage, { page: 3, fraction: 0.9 })).toBe("b2:s0");
  });
});
