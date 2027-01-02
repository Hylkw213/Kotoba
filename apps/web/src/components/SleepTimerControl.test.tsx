import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  SleepTimerControl,
  formatPreset,
  formatSleepRemaining,
} from "./SleepTimerControl";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import { SLEEP_FADE_MS } from "../player/sleepTimer";

(
  globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const player = { pause: vi.fn(), setFadeGain: vi.fn(), jumpedTo: vi.fn((_: string) => false) };
vi.mock("../player/PlayerContext", () => ({ usePlayer: () => player }));
const endSession = vi.fn();
vi.mock("../player/hooks/useListeningSessions", () => ({
  endListeningSession: () => endSession(),
}));

describe("formatSleepRemaining", () => {
  it("formats m:ss and h:mm:ss", () => {
    expect(formatSleepRemaining(12 * 60_000 + 4_000)).toBe("12:04");
    expect(formatSleepRemaining(61_000 * 60)).toBe("1:01:00");
    expect(formatSleepRemaining(0)).toBe("0:00");
  });
});

describe("formatPreset", () => {
  it("says minutes under an hour, hours from one", () => {
    expect(formatPreset(45)).toBe("45 min");
    expect(formatPreset(60)).toBe("60 min");
    expect(formatPreset(90)).toBe("90 min");
    expect(formatPreset(120)).toBe("120 min");
  });
});

describe("SleepTimerControl", () => {
  let container: HTMLDivElement;
  let root: Root;
  const q = (sel: string) => container.querySelector<HTMLElement>(sel)!;
  const click = (el: Element) =>
    act(
      () => void el.dispatchEvent(new MouseEvent("click", { bubbles: true })),
    );
  const item = (name: string) =>
    [
      ...container.querySelectorAll<HTMLButtonElement>(
        ".player-bar-sleep-popover button",
      ),
    ].find((b) => b.firstChild?.textContent === name)!;
  const ring = () => q(".player-bar-sleep-ring-left");
  const tip = () => q(".player-bar-sleep").getAttribute("title");
  const advance = (ms: number) => act(() => void vi.advanceTimersByTime(ms));

  beforeEach(() => {
    vi.useFakeTimers();
    player.pause.mockReset();
    player.setFadeGain.mockReset();
    player.jumpedTo.mockReset().mockReturnValue(false);
    endSession.mockReset();
    useReaderStore.setState({
      currentDoc: { id: "d", speed: 1, total_words: 100 } as never,
      chunks: [
        { id: "k1", chapter_id: "c1" },
        { id: "k2", chapter_id: "c1" },
        { id: "k3", chapter_id: "c2" },
      ] as never,
      currentChapterId: "c1",
    });
    useAudioStore.setState({
      volume: 0.6,
      currentChunkId: "k1",
      positionOffsetS: 0,
      chunkDurationsS: [10, 10, 10],
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => root.render(<SleepTimerControl />));
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    vi.useRealTimers();
  });

  it("opens a popover with end of chapter first, then the lengths, and no Cancel while idle", () => {
    expect(q(".player-bar-sleep-ring")).toBeNull();
    expect(tip()).toBe("Stop playing after…");
    click(q(".player-bar-sleep"));
    const names = [
      ...container.querySelectorAll(".player-bar-sleep-popover button"),
    ].map((b) => b.textContent);
    expect(names).toEqual([
      "End of chapter",
      "15 min",
      "30 min",
      "45 min",
      "60 min",
      "90 min",
      "120 min",
    ]);
    expect(q(".player-bar-sleep-heading").textContent).toBe(
      "Stop playing after",
    );
  });

  it("shows a ring that empties, the time left in the tooltip, and keeps the button's width", () => {
    click(q(".player-bar-sleep"));
    click(item("15 min"));
    // No text on the button: it stays a 32px icon.
    expect(q(".player-bar-sleep").textContent).toBe("");
    expect(tip()).toBe("Stops in 15:00");
    expect(ring().dataset.fraction).toBe("1.000");
    advance(450_000);
    expect(tip()).toBe("Stops in 7:30");
    expect(ring().dataset.fraction).toBe("0.500");
    click(q(".player-bar-sleep"));
    expect(item("Cancel timer").textContent).toBe("Cancel timer7:30 left");
    click(item("Cancel timer"));
    expect(q(".player-bar-sleep-ring")).toBeNull();
    advance(60_000);
    expect(player.pause).not.toHaveBeenCalled();
  });

  it("fades, then pauses, ends the listening session and restores the volume", () => {
    click(q(".player-bar-sleep"));
    click(item("15 min"));
    advance(15 * 60_000 - SLEEP_FADE_MS - 500);
    expect(player.setFadeGain).not.toHaveBeenCalled();
    advance(5_000); // 5 s into the 10 s fade
    const last = player.setFadeGain.mock.calls.at(-1)![0];
    expect(last).toBeGreaterThan(0.4);
    expect(last).toBeLessThan(0.6);
    expect(player.pause).not.toHaveBeenCalled();
    advance(5_500);
    expect(player.pause).toHaveBeenCalledTimes(1);
    expect(endSession).toHaveBeenCalledTimes(1);
    expect(player.setFadeGain.mock.calls.at(-1)).toEqual([1]);
    // The user's volume setting is never touched by the fade.
    expect(useAudioStore.getState().volume).toBe(0.6);
    expect(q(".player-bar-sleep-ring")).toBeNull();
  });

  it("using the app near the end does not extend the timer", () => {
    click(q(".player-bar-sleep"));
    click(item("15 min"));
    advance(15 * 60_000 - 30_000);
    act(
      () =>
        void document.dispatchEvent(new KeyboardEvent("keydown", { key: " " })),
    );
    act(
      () =>
        void document.dispatchEvent(
          new MouseEvent("pointerdown", { bubbles: true }),
        ),
    );
    advance(31_000);
    expect(player.pause).toHaveBeenCalledTimes(1);
  });

  it("end of chapter pauses when playback reaches the chapter end", () => {
    click(q(".player-bar-sleep"));
    click(item("End of chapter"));
    expect(tip()).toBe("Stops at the end of the chapter");
    advance(250);
    expect(tip()).toBe("Stops at the end of the chapter, 0:20 left");
    expect(ring().dataset.fraction).toBe("1.000");
    // Chapter c1 is 20 s long; play 12 s in.
    act(() =>
      useAudioStore.setState({ currentChunkId: "k2", positionOffsetS: 2 }),
    );
    advance(300);
    expect(player.pause).not.toHaveBeenCalled();
    act(() => useAudioStore.setState({ positionOffsetS: 9.9 }));
    advance(300);
    expect(player.pause).toHaveBeenCalledTimes(1);
    expect(player.setFadeGain.mock.calls.at(-1)).toEqual([1]);
  });

  it("pauses when playback naturally crosses into the next chapter, even past the slack window", () => {
    act(() => useAudioStore.setState({ currentChunkId: "k2", positionOffsetS: 1 }));
    click(q(".player-bar-sleep"));
    click(item("End of chapter"));
    // Last chunk of c1 nearly done (position well inside, tick misses the window)...
    act(() => useAudioStore.setState({ positionOffsetS: 5 }));
    advance(250);
    expect(player.pause).not.toHaveBeenCalled();
    // ...then the player rolls straight into c2 between ticks.
    act(() => useAudioStore.setState({ currentChunkId: "k3", positionOffsetS: 0 }));
    expect(player.pause).toHaveBeenCalledTimes(1);
    expect(q(".player-bar-sleep-ring")).toBeNull();
  });

  it("pauses on a short heading chunk at the boundary", () => {
    useReaderStore.setState({
      chunks: [
        { id: "k1", chapter_id: "c1" },
        { id: "kh", chapter_id: "c2" },
        { id: "k3", chapter_id: "c2" },
      ] as never,
    });
    useAudioStore.setState({ currentChunkId: "k1", chunkDurationsS: [10, 0.1, 10] });
    click(q(".player-bar-sleep"));
    click(item("End of chapter"));
    advance(250);
    act(() => useAudioStore.setState({ currentChunkId: "kh", positionOffsetS: 0 }));
    advance(250);
    expect(player.pause).toHaveBeenCalledTimes(1);
  });

  it("re-targets when the user jumps on from the chapter's last part", () => {
    act(() => useAudioStore.setState({ currentChunkId: "k2", positionOffsetS: 1 }));
    click(q(".player-bar-sleep"));
    click(item("End of chapter"));
    advance(250);
    // Also right to where the next chapter starts.
    player.jumpedTo.mockImplementation((id) => id === "k3");
    act(() => useAudioStore.setState({ currentChunkId: "k3", positionOffsetS: 0 }));
    advance(300);
    expect(player.pause).not.toHaveBeenCalled();
    expect(tip()).toBe("Stops at the end of the chapter, 0:10 left");
    act(() => useAudioStore.setState({ positionOffsetS: 9.9 }));
    advance(300);
    expect(player.pause).toHaveBeenCalledTimes(1);
  });

  it("re-targets when the user jumps to another chapter", () => {
    click(q(".player-bar-sleep"));
    click(item("End of chapter"));
    // Jump from mid c1 (not its last chunk) into c2.
    act(() => useAudioStore.setState({ currentChunkId: "k3", positionOffsetS: 1 }));
    advance(300);
    expect(player.pause).not.toHaveBeenCalled();
    // Re-aimed at c2: the ring starts full again.
    expect(ring().dataset.fraction).toBe("1.000");
    // c2 ends at 30 s of book time; reaching it pauses.
    act(() => useAudioStore.setState({ positionOffsetS: 9.9 }));
    advance(300);
    expect(player.pause).toHaveBeenCalledTimes(1);
  });
});
