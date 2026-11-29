import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  NowPlayingBar,
  formatClock,
  interpolatePositionMs,
  isStale,
  type NowPlayingReceived,
} from "./NowPlayingBar";
import type { NowPlaying } from "../api/types";
import { ApiError } from "../api/client";
import { useReaderStore } from "../store/reader";
import { useConnectStore } from "../connect/connectStore";

const postPhoneCommand = vi.fn();
vi.mock("../api/client", async (orig) => ({
  ...(await orig<typeof import("../api/client")>()),
  postPhoneCommand: (c: unknown) => postPhoneCommand(c),
}));

const base: NowPlaying = {
  doc_id: "d1", export_id: "e1", title: "Moby Dick", chapter_title: "Loomings", playing: true,
  position_ms: 10_000, duration_ms: 100_000, speed: 2, sentence_id: null,
  updated_at: "2026-01-01T00:00:00Z", device_name: "Pixel 8",
};
const rec = (over: Partial<NowPlaying> = {}, receivedAt = 1000): NowPlayingReceived => ({ state: { ...base, ...over }, receivedAt });

describe("interpolation", () => {
  it("advances by elapsed * speed while playing, clamped to duration", () => {
    expect(interpolatePositionMs(rec(), 1000 + 5000)).toBe(20_000);
    expect(interpolatePositionMs(rec(), 1000 + 500_000)).toBe(100_000);
  });
  it("holds while paused", () => {
    expect(interpolatePositionMs(rec({ playing: false }), 99_999)).toBe(10_000);
  });
  it("playing states go stale after 30 s, paused ones do not", () => {
    expect(isStale(rec(), 1000 + 29_000)).toBe(false);
    expect(isStale(rec(), 1000 + 31_000)).toBe(true);
    expect(isStale(rec({ playing: false }), 1000 + 600_000)).toBe(false);
  });
  it("formats clocks", () => {
    expect(formatClock(65_000)).toBe("1:05");
    expect(formatClock(3_725_000)).toBe("1:02:05");
  });
});

describe("NowPlayingBar", () => {
  let root: Root;
  let container: HTMLDivElement;
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval", "Date"] });
    vi.setSystemTime(1000);
    postPhoneCommand.mockReset().mockResolvedValue(undefined);
    useConnectStore.setState({ phone: null, remote: { connected: true, device_name: "Pixel 8" } });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.useRealTimers();
  });

  it("shows device, book, chapter and opens the book", () => {
    const onOpen = vi.fn();
    act(() => root.render(<NowPlayingBar received={rec()} onOpen={onOpen} />));
    const text = container.textContent ?? "";
    expect(text).toContain("Playing on Pixel 8");
    expect(text).toContain("Moby Dick");
    expect(text).toContain("Loomings");
    act(() => container.querySelector<HTMLButtonElement>(".np-title")!.click());
    expect(onOpen).toHaveBeenCalledWith("d1");
    act(() => container.querySelector<HTMLButtonElement>(".np-cover")!.click());
    expect(onOpen).toHaveBeenCalledTimes(2);
  });

  it("says Paused and falls back to 'your phone'", () => {
    useConnectStore.setState({ remote: { connected: false, device_name: null } });
    act(() => root.render(<NowPlayingBar received={rec({ playing: false, device_name: null })} onOpen={() => {}} />));
    expect(container.textContent).toContain("Paused on your phone");
  });

  it("ticks the time locally while playing", () => {
    act(() => root.render(<NowPlayingBar received={rec()} onOpen={() => {}} />));
    expect(container.textContent).toContain("0:10");
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(container.textContent).toContain("0:20");
  });

  const click = async (label: string) => {
    await act(async () => {
      container.querySelector<HTMLButtonElement>(`[aria-label="${label}"]`)!.click();
    });
  };

  it("is a remote: play/pause, skips, chapters and speed post commands to the phone", async () => {
    act(() => root.render(<NowPlayingBar received={rec()} onOpen={() => {}} />));
    await click("Pause");
    await click("Back 15 seconds");
    await click("Forward 30 seconds");
    await click("Previous chapter");
    await click("Next chapter");
    const select = container.querySelector<HTMLSelectElement>('select[aria-label="Phone playback speed"]')!;
    await act(async () => {
      select.value = "1.5";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(postPhoneCommand.mock.calls.map((c) => c[0])).toEqual([
      { action: "pause" },
      { action: "skip", delta_ms: -15000 },
      { action: "skip", delta_ms: 30000 },
      { action: "chapter", delta: -1 },
      { action: "chapter", delta: 1 },
      { action: "speed", speed: 1.5 },
    ]);
  });

  it("uses the configured skip intervals for labels and commands", async () => {
    useReaderStore.setState({ settings: { skip_back_s: 10, skip_forward_s: 45 } as never });
    try {
      act(() => root.render(<NowPlayingBar received={rec()} onOpen={() => {}} />));
      await click("Back 10 seconds");
      await click("Forward 45 seconds");
      expect(postPhoneCommand.mock.calls.map((c) => c[0])).toEqual([
        { action: "skip", delta_ms: -10000 },
        { action: "skip", delta_ms: 45000 },
      ]);
    } finally {
      useReaderStore.setState({ settings: null as never });
    }
  });

  it("offers Play when paused", async () => {
    act(() => root.render(<NowPlayingBar received={rec({ playing: false })} onOpen={() => {}} />));
    await click("Play");
    expect(postPhoneCommand).toHaveBeenCalledWith({ action: "play" });
  });

  it("seeks to the dropped position, in milliseconds", async () => {
    act(() => root.render(<NowPlayingBar received={rec({ playing: false })} onOpen={() => {}} />));
    const range = container.querySelector<HTMLInputElement>('input[type="range"]')!;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => {
      setter.call(range, "40000");
      range.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(container.textContent).toContain("0:40");
    await act(async () => {
      range.dispatchEvent(new Event("blur", { bubbles: false }));
      range.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    });
    await act(async () => {
      range.dispatchEvent(new Event("pointerup", { bubbles: true }));
    });
    expect(postPhoneCommand).toHaveBeenCalledWith({ action: "seek", position_ms: 40000 });
  });

  it("shows 'Phone not connected' inline on a 409", async () => {
    postPhoneCommand.mockRejectedValue(new ApiError(409, "phone_not_connected"));
    act(() => root.render(<NowPlayingBar received={rec()} onOpen={() => {}} />));
    await click("Pause");
    expect(container.querySelector('[role="status"]')?.textContent).toBe("Phone not connected");
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("Play here continues the phone's book on this computer", async () => {
    const onPlayHere = vi.fn().mockResolvedValue(true);
    act(() => root.render(<NowPlayingBar received={rec()} onOpen={() => {}} onPlayHere={onPlayHere} />));
    await act(async () => {
      container.querySelector<HTMLButtonElement>(".now-playing-here")!.click();
    });
    expect(onPlayHere).toHaveBeenCalledTimes(1);
  });

  it("full bar has the devices button (with Stop) before Play here; compact has none", async () => {
    act(() => root.render(<NowPlayingBar received={rec()} onOpen={() => {}} onPlayHere={async () => true} />));
    const btn = container.querySelector<HTMLButtonElement>('[aria-label="Connect to a device"]')!;
    expect(btn).not.toBeNull();
    expect(btn.compareDocumentPosition(container.querySelector(".now-playing-here")!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    await act(async () => btn.click());
    expect(container.querySelector('[aria-label^="Stop on"]')).not.toBeNull();
    expect(container.querySelector(".now-playing-here")?.textContent).toBe("Play here");
  });

  it("compact: a slim strip with play/pause and Play here only", async () => {
    act(() => root.render(<NowPlayingBar received={rec()} compact onOpen={() => {}} onPlayHere={async () => true} />));
    expect(container.querySelector('[aria-label="Connect to a device"]')).toBeNull();
    expect(container.textContent).toContain("Playing on Pixel 8");
    expect(container.textContent).toContain("Moby Dick");
    expect(container.querySelector('input[type="range"]')).toBeNull();
    expect(container.querySelector("select")).toBeNull();
    expect(container.querySelector('[aria-label="Next chapter"]')).toBeNull();
    await click("Pause");
    expect(postPhoneCommand).toHaveBeenCalledWith({ action: "pause" });
  });

  it("the inline message replaces the device line instead of adding a row", async () => {
    postPhoneCommand.mockRejectedValue(new ApiError(409, "phone_not_connected"));
    act(() => root.render(<NowPlayingBar received={rec()} onOpen={() => {}} />));
    await click("Pause");
    expect(container.querySelectorAll(".now-playing-device")).toHaveLength(1);
    expect(container.textContent).not.toContain("Playing on Pixel 8");
  });

  it("prefers the phone-reported device name over the pairing name", () => {
    useConnectStore.setState({ remote: { connected: true, device_name: "SM-A725F" } });
    act(() => root.render(<NowPlayingBar received={rec({ device_name: "Hylkw's A72" })} onOpen={() => {}} />));
    expect(container.textContent).toContain("Playing on Hylkw's A72");
    expect(container.textContent).not.toContain("SM-A725F");
  });
});
