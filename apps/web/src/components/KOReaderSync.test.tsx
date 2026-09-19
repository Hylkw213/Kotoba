import { describe, it, expect } from "vitest";
import { KOReaderSync } from "./KOReaderSync";

describe("KOReaderSync", () => {
  it("component is exported and defined", () => {
    expect(KOReaderSync).toBeDefined();
    expect(typeof KOReaderSync).toBe("function");
  });
});
