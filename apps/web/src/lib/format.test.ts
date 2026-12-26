import { describe, expect, it } from "vitest";
import { formatBytes, formatClock, formatDuration, formatMemory, formatTimeLeft } from "./format";

describe("format", () => {
  it("formats sizes in decimal units", () => {
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(300e6)).toBe("300 MB");
    expect(formatBytes(2545e6)).toBe("2.5 GB");
    expect(formatBytes(999_700)).toBe("1.0 MB");
    expect(formatBytes(42.4e9)).toBe("42 GB");
  });

  it("formats memory counted in MiB", () => {
    expect(formatMemory(3789)).toBe("3.7 GB");
  });

  it("formats durations", () => {
    expect(formatDuration(0)).toBe("0 min");
    expect(formatDuration(20)).toBe("<1 min");
    expect(formatDuration(90)).toBe("2 min");
    expect(formatDuration(3600)).toBe("1 h");
    expect(formatDuration(3600 + 5 * 60)).toBe("1 h 5 min");
    expect(formatDuration(9600)).toBe("2 h 40 min");
    expect(formatDuration(7 * 3600 + 59 * 60 + 40)).toBe("8 h");
  });

  it("formats time left", () => {
    expect(formatTimeLeft(20)).toBe("less than a minute left");
    expect(formatTimeLeft(45)).toBe("1 min left");
    expect(formatTimeLeft(65 * 60)).toBe("1 h 5 min left");
    expect(formatTimeLeft(null)).toBeNull();
    expect(formatTimeLeft(-1)).toBeNull();
  });

  it("formats clocks", () => {
    expect(formatClock(65)).toBe("1:05");
    expect(formatClock(3725)).toBe("1:02:05");
    expect(formatClock(Number.NaN)).toBe("--:--");
  });
});
