import { describe, expect, it } from "vitest";
import { formatEstimate, formatSize, prepareSeconds, remainingAudioSeconds, speedLabel } from "./prepareEstimate";

describe("prepareEstimate", () => {
  it("turns words into audio seconds, minus what's done, at the book's speed", () => {
    expect(remainingAudioSeconds(155 * 60)).toBe(3600);
    expect(remainingAudioSeconds(155 * 60, 1, 0.25)).toBe(2700);
    expect(remainingAudioSeconds(155 * 60, 1.5)).toBe(2400);
    expect(remainingAudioSeconds(null)).toBeNull();
    expect(remainingAudioSeconds(0)).toBeNull();
  });

  it("divides by the model's speed", () => {
    expect(prepareSeconds(3600, { speed_x: 4 })).toBe(900);
    expect(prepareSeconds(3600, { speed_x: null })).toBeNull();
    expect(prepareSeconds(null, { speed_x: 4 })).toBeNull();
  });

  it("rounds like a person would say it", () => {
    expect(formatEstimate(20)).toBe("under a minute");
    expect(formatEstimate(4 * 60 + 10)).toBe("about 4 min");
    expect(formatEstimate(23 * 60)).toBe("about 25 min");
    expect(formatEstimate(2.3 * 3600)).toBe("about 2.5 h");
    expect(formatEstimate(3 * 3600)).toBe("about 3 h");
    expect(formatEstimate(14.4 * 3600)).toBe("about 14 h");
    expect(formatEstimate(3 * 86400)).toBe("about 3 days");
    expect(formatEstimate(null)).toBeNull();
  });

  it("labels speed and size", () => {
    expect(speedLabel({ speed_x: 4, device: "cpu", speed_measured: false })).toBe("about 4× faster than listening on your processor");
    expect(speedLabel({ speed_x: 27.4, device: "gpu", speed_measured: true })).toBe("27× faster than listening on your graphics card");
    expect(speedLabel({ speed_x: 0.3, device: "cpu", speed_measured: false })).toBe("slower than listening on your processor (0.3×)");
    expect(formatSize(2545)).toBe("2.5 GB");
    expect(formatSize(300)).toBe("300 MB");
  });
});
