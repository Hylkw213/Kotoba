import { describe, expect, it } from "vitest";
import type { WordTiming } from "../api/types";
import { matchWordAtOffset } from "./wordMatch";

const w = (t: string, s: number, cs: number, ce: number): WordTiming => ({ w: t, s, e: s + 0.3, char_start: cs, char_end: ce });

describe("matchWordAtOffset", () => {
  const text = "Hello, brave world.";
  const words = [w("Hello", 0, 0, 5), w("brave", 0.4, 7, 12), w("world", 0.9, 13, 18)];

  it("matches by char offset, ignoring punctuation", () => {
    expect(matchWordAtOffset(text, 9, words)?.index).toBe(1);
    expect(matchWordAtOffset(text, 0, words)?.index).toBe(0);
  });
  it("treats the offset just past a word's end as that word", () => {
    expect(matchWordAtOffset(text, 12, words)?.index).toBe(1);
  });
  it("returns null on whitespace/out of range", () => {
    expect(matchWordAtOffset(text, 6, words)).toBeNull();
    expect(matchWordAtOffset(text, 99, words)).toBeNull();
  });
  it("falls back to word index when timings carry no offsets", () => {
    const bare = words.map((x) => ({ ...x, char_start: 0, char_end: 0 }));
    expect(matchWordAtOffset(text, 14, bare)?.index).toBe(2);
  });
  it("index fallback gives up when counts differ (number rewrite)", () => {
    const t = "In 1956 we left.";
    const spoken = ["In", "nineteen", "fifty", "six", "we", "left"].map((x, i) => w(x, i, 0, 0));
    expect(matchWordAtOffset(t, 12, spoken)).toBeNull();
  });
  it("number rewrite with offsets seeks to the number's first spoken word", () => {
    const t = "In 1956 we left.";
    const spoken = [
      w("In", 0, 0, 2),
      w("nineteen", 0.2, 3, 7),
      w("fifty", 0.6, 3, 7),
      w("six", 0.9, 3, 7),
      w("we", 1.2, 8, 10),
    ];
    expect(matchWordAtOffset(t, 5, spoken)).toMatchObject({ index: 1 });
  });
  it("rejects a word whose text disagrees", () => {
    expect(matchWordAtOffset(text, 9, [w("zebra", 0, 7, 12)])).toBeNull();
  });
});
