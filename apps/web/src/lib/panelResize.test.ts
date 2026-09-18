import { afterEach, describe, expect, it, vi } from "vitest";
import {
  CHAPTER_NAV_SIZE,
  SIDEBAR_SIZE,
  clampDividerWidth,
  loadStoredWidth,
  storeWidth,
} from "./panelResize";

describe("clampDividerWidth", () => {
  it("applies the delta plainly when the result is inside [min, max]", () => {
    expect(clampDividerWidth(280, 50, SIDEBAR_SIZE, 1600)).toBe(330);
    expect(clampDividerWidth(280, -50, SIDEBAR_SIZE, 1600)).toBe(230);
  });

  it("clamps at the panel's min and max", () => {
    expect(clampDividerWidth(280, -10_000, SIDEBAR_SIZE, 1600)).toBe(SIDEBAR_SIZE.min);
    expect(clampDividerWidth(280, 10_000, SIDEBAR_SIZE, 1600)).toBe(SIDEBAR_SIZE.max);
  });

  it("caps at (container − minOther) when that is below the absolute max", () => {
    // 700px container − 320px neighbouring minimum = 380px cap (< 480 max).
    expect(clampDividerWidth(280, 10_000, SIDEBAR_SIZE, 700)).toBe(380);
  });

  it("drops the floor below min when the container can't fit both minimums", () => {
    // 300px container − 320px minOther = −20 → cap 0, floor 0.
    expect(clampDividerWidth(280, 10_000, SIDEBAR_SIZE, 300)).toBe(0);
    expect(clampDividerWidth(280, -10_000, SIDEBAR_SIZE, 300)).toBe(0);
  });

  it("never goes negative even for absurd containers", () => {
    expect(clampDividerWidth(100, -10_000, CHAPTER_NAV_SIZE, 10)).toBeGreaterThanOrEqual(0);
  });
});

describe("loadStoredWidth", () => {
  afterEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("returns the initial width when nothing is stored", () => {
    expect(loadStoredWidth("k", SIDEBAR_SIZE)).toBe(SIDEBAR_SIZE.initial);
  });

  it("returns the stored value when it is inside [min, max]", () => {
    window.localStorage.setItem("k", "330");
    expect(loadStoredWidth("k", SIDEBAR_SIZE)).toBe(330);
  });

  it("clamps stored values into [min, max]", () => {
    window.localStorage.setItem("k", "1");
    expect(loadStoredWidth("k", SIDEBAR_SIZE)).toBe(SIDEBAR_SIZE.min);
    window.localStorage.setItem("k", "90000");
    expect(loadStoredWidth("k", SIDEBAR_SIZE)).toBe(SIDEBAR_SIZE.max);
  });

  it("falls back to the initial width for non-numeric junk", () => {
    for (const junk of ["abc", "NaN", "12.5.7"]) {
      window.localStorage.setItem("k", junk);
      expect(loadStoredWidth("k", SIDEBAR_SIZE)).toBe(SIDEBAR_SIZE.initial);
    }
  });

  it("falls back when localStorage itself is unavailable", () => {
    vi.spyOn(window.localStorage, "getItem").mockImplementation(() => {
      throw new Error("storage disabled");
    });
    expect(loadStoredWidth("k", CHAPTER_NAV_SIZE)).toBe(CHAPTER_NAV_SIZE.initial);
  });
});

describe("storeWidth", () => {
  afterEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
  });

  it("stores whole pixels", () => {
    storeWidth("k", 300.4);
    expect(window.localStorage.getItem("k")).toBe("300");
  });

  it("silently swallows storage failures", () => {
    vi.spyOn(window.localStorage, "setItem").mockImplementation(() => {
      throw new Error("storage disabled");
    });
    expect(() => storeWidth("k", 123.9)).not.toThrow();
  });
});
