import { describe, expect, it, vi } from "vitest";
import type { KotobaDesktopBridge } from "../lib/desktop";
import { ScreenOverlayPublisher } from "./screenOverlay";

function setup() {
  const setOverlay = vi.fn();
  const bridge: KotobaDesktopBridge = { pickFolder: async () => null, setOverlay };
  return { setOverlay, pub: new ScreenOverlayPublisher(() => bridge) };
}
const on = { enabled: true, active: true, text: "Hello there.", title: "Book" };

describe("ScreenOverlayPublisher", () => {
  it("pushes a new sentence and dedupes identical updates", () => {
    const { setOverlay, pub } = setup();
    pub.update(on);
    pub.update({ ...on });
    expect(setOverlay).toHaveBeenCalledTimes(1);
    expect(setOverlay).toHaveBeenLastCalledWith({
      visible: true,
      text: "Hello there.",
      title: "Book",
      prev: "",
      wordStart: -1,
      wordEnd: -1,
    });
    pub.update({ ...on, text: "Next one." });
    expect(setOverlay).toHaveBeenCalledTimes(2);
  });

  it("publishes prev and the word range, deduping on the range", () => {
    const { setOverlay, pub } = setup();
    pub.update({ ...on, prev: " Before. ", word: { start: 0, end: 5 } });
    expect(setOverlay).toHaveBeenLastCalledWith(
      expect.objectContaining({ prev: "Before.", wordStart: 0, wordEnd: 5 }),
    );
    pub.update({ ...on, prev: "Before.", word: { start: 0, end: 5 } });
    expect(setOverlay).toHaveBeenCalledTimes(1);
    pub.update({ ...on, prev: "Before.", word: { start: 6, end: 11 } });
    expect(setOverlay).toHaveBeenCalledTimes(2);
    pub.update({ ...on, prev: "Before.", word: null });
    expect(setOverlay).toHaveBeenLastCalledWith(expect.objectContaining({ wordStart: -1, wordEnd: -1 }));
  });

  it("shifts the word range by trimmed leading whitespace and rejects out-of-range", () => {
    const { setOverlay, pub } = setup();
    pub.update({ ...on, text: "  Hello there.", word: { start: 2, end: 7 } });
    expect(setOverlay).toHaveBeenLastCalledWith(expect.objectContaining({ wordStart: 0, wordEnd: 5 }));
    pub.update({ ...on, text: "  Hello there.", word: { start: 0, end: 99 } });
    expect(setOverlay).toHaveBeenLastCalledWith(expect.objectContaining({ wordStart: -1, wordEnd: -1 }));
  });

  it("never calls the bridge while the setting is off", () => {
    const { setOverlay, pub } = setup();
    pub.update({ ...on, enabled: false });
    pub.update({ ...on, enabled: false, text: "Other." });
    pub.hide();
    expect(setOverlay).not.toHaveBeenCalled();
  });

  it("hides once on pause, and again shows on resume", () => {
    const { setOverlay, pub } = setup();
    pub.update(on);
    pub.update({ ...on, active: false });
    pub.update({ ...on, active: false });
    expect(setOverlay).toHaveBeenCalledTimes(2);
    expect(setOverlay).toHaveBeenLastCalledWith({
      visible: false,
      text: "",
      title: "",
      prev: "",
      wordStart: -1,
      wordEnd: -1,
    });
    pub.update(on);
    expect(setOverlay).toHaveBeenCalledTimes(3);
  });

  it("sends one final hide when the setting is turned off, and on doc close", () => {
    const { setOverlay, pub } = setup();
    pub.update(on);
    pub.update({ ...on, enabled: false });
    expect(setOverlay).toHaveBeenLastCalledWith({
      visible: false,
      text: "",
      title: "",
      prev: "",
      wordStart: -1,
      wordEnd: -1,
    });
    pub.update(on);
    pub.hide();
    expect(setOverlay).toHaveBeenCalledTimes(4);
  });

  it("is a no-op without a bridge or setOverlay", () => {
    const a = new ScreenOverlayPublisher(() => undefined);
    a.update(on);
    const b = new ScreenOverlayPublisher(() => ({ pickFolder: async () => null }));
    b.update(on);
  });
});
