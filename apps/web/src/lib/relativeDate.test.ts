import { describe, expect, it } from "vitest";
import { formatRelativeDate } from "./relativeDate";

const NOW = new Date("2026-09-13T12:00:00Z");

describe("formatRelativeDate", () => {
  it("returns 'today' for the same day", () => {
    expect(formatRelativeDate("2026-09-13T01:00:00Z", NOW)).toBe("today");
  });

  it("returns 'yesterday' for one day back", () => {
    expect(formatRelativeDate("2026-09-12T01:00:00Z", NOW)).toBe("yesterday");
  });

  it("returns 'N days ago' under a week", () => {
    expect(formatRelativeDate("2026-09-08T12:00:00Z", NOW)).toBe("5 days ago");
  });

  it("returns 'N weeks ago' under a month", () => {
    expect(formatRelativeDate("2026-08-25T12:00:00Z", NOW)).toBe("2 weeks ago");
  });

  it("returns 'N months ago' under a year", () => {
    expect(formatRelativeDate("2026-05-01T12:00:00Z", NOW)).toBe("4 months ago");
  });

  it("returns 'N years ago' beyond a year", () => {
    expect(formatRelativeDate("2024-01-01T12:00:00Z", NOW)).toBe("2 years ago");
  });

  it("falls back gracefully for an unparseable date", () => {
    expect(formatRelativeDate("not-a-date", NOW)).toBe("unknown date");
  });
});
