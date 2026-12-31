import { describe, expect, it } from "vitest";
import { dropIndex, dropPlace, placeOf, type CardBox } from "./dragReorder";
import { reordered } from "./ownOrder";

/** Two lines of three cards, 100 x 150, 20 apart. */
const cards: CardBox[] = [0, 1, 2, 3, 4, 5].map((i) => ({ left: (i % 3) * 120, top: Math.floor(i / 3) * 170, width: 100, height: 150 }));

describe("dragging cards into order", () => {
  it("lands in the place it is closest to, also on another line", () => {
    expect(dropPlace(cards, 0, 10, 5)).toBe(0);
    expect(dropPlace(cards, 0, 70, 0)).toBe(1);
    expect(dropPlace(cards, 0, 120, 170)).toBe(4);
    expect(dropPlace(cards, 5, -9000, -9000)).toBe(0);
  });

  it("passes a row at its middle, and a taller one (the Queue's banner) sooner", () => {
    const rows = [{ top: 0, height: 170 }, { top: 200, height: 80 }, { top: 280, height: 80 }];
    expect(dropIndex(rows, 1, -65)).toBe(1);
    expect(dropIndex(rows, 1, -75)).toBe(0);
    expect(dropIndex(rows, 2, -39)).toBe(2);
    expect(dropIndex(rows, 2, -41)).toBe(1);
    expect(dropIndex(rows, 1, 41)).toBe(2);
  });

  it("makes the cards in between move up one place", () => {
    const places = (from: number, to: number) => [0, 1, 2, 3].map((i) => (i === from ? to : placeOf(i, from, to)));
    expect(places(0, 2)).toEqual([2, 0, 1, 3]);
    expect(places(3, 1)).toEqual([0, 2, 3, 1]);
  });

  it("leaves what a filter hides where it is", () => {
    expect(reordered(["a", "b", "c", "d"], ["d", "a"])).toEqual(["d", "b", "c", "a"]);
    expect(reordered(["a", "b"], ["x", "b", "b", "a"])).toEqual(["b", "a"]);
  });
});
