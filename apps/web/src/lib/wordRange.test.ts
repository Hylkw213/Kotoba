import { describe, expect, it } from "vitest";
import { wordRangeAt } from "./wordRange";

const w = (t: string, o: number) => {
  const r = wordRangeAt(t, o);
  return r && t.slice(r[0], r[1]);
};

describe("wordRangeAt", () => {
  it("expands plain words and ignores punctuation", () => {
    expect(w("Hello, world.", 8)).toBe("world");
    expect(w("Hello, world.", 5)).toBe("Hello"); // right edge
    expect(w("Hello, world.", 6)).toBeNull();
  });
  it("keeps hyphenated and possessive words whole", () => {
    expect(w("to el-Sisi;", 6)).toBe("el-Sisi");
    expect(w("Nasser’s era", 3)).toBe("Nasser’s");
    expect(w("it's fine", 1)).toBe("it's");
  });
  it("handles Unicode letters", () => {
    expect(w("to Erdoğan.", 6)).toBe("Erdoğan");
    expect(w("Atatürk to", 2)).toBe("Atatürk");
  });
  it("does not swallow dangling quotes or dashes", () => {
    expect(w("'dogs' - cats", 2)).toBe("dogs");
    expect(w("'dogs' - cats", 7)).toBeNull();
  });
});
