import { describe, expect, it } from "vitest";
import {
  MediaSessionController,
  toMediaSessionPlaybackState,
  type MediaSessionDeps,
  type MediaSessionPositionInput,
  type MinimalMediaSession,
} from "./mediaSession";

/** Captures every `setActionHandler`/`setPositionState` call so tests can
 * both inspect what got registered and invoke a captured handler directly
 * -- mirroring `tabLock.test.ts`'s `FakeBroadcastChannel` pattern (a
 * hand-written fake standing in for a browser API vitest/jsdom doesn't
 * implement). */
class FakeMediaSession implements MinimalMediaSession {
  playbackState: "playing" | "paused" | "none" = "none";
  metadata: unknown = null;
  handlers = new Map<string, ((details: unknown) => void) | null>();
  positionStateCalls: Array<MediaSessionPositionInput | undefined> = [];

  setActionHandler(action: string, handler: ((details: unknown) => void) | null): void {
    this.handlers.set(action, handler);
  }

  setPositionState(state?: MediaSessionPositionInput): void {
    this.positionStateCalls.push(state);
  }

  /** Test helper: invoke whatever handler was registered for `action` (or
   * throw if none was) -- this is the "assert via the module's exported
   * mapping" the real Media Session API doesn't allow (registered handlers
   * aren't otherwise retrievable/invokable from JS once handed to a real
   * browser's `navigator.mediaSession`). */
  fire(action: string, details?: unknown): void {
    const handler = this.handlers.get(action);
    if (!handler) throw new Error(`no handler registered for "${action}"`);
    handler(details);
  }
}

function makeDeps(): { deps: MediaSessionDeps; calls: Record<string, unknown[]> } {
  const calls: Record<string, unknown[]> = {
    play: [],
    pause: [],
    stop: [],
    previoustrack: [],
    nexttrack: [],
    seekbackward: [],
    seekforward: [],
  };
  const deps: MediaSessionDeps = {
    onPlay: () => calls.play.push(true),
    onPause: () => calls.pause.push(true),
    onStop: () => calls.stop.push(true),
    onPreviousTrack: () => calls.previoustrack.push(true),
    onNextTrack: () => calls.nexttrack.push(true),
    onSeekBackward: (offsetS) => calls.seekbackward.push(offsetS),
    onSeekForward: (offsetS) => calls.seekforward.push(offsetS),
  };
  return { deps, calls };
}

describe("toMediaSessionPlaybackState", () => {
  it("maps idle to none", () => {
    expect(toMediaSessionPlaybackState("idle")).toBe("none");
  });

  it("maps every actively-playing-ish state to playing", () => {
    expect(toMediaSessionPlaybackState("playing")).toBe("playing");
    expect(toMediaSessionPlaybackState("buffering")).toBe("playing");
    expect(toMediaSessionPlaybackState("seeking")).toBe("playing");
    expect(toMediaSessionPlaybackState("loading")).toBe("playing");
  });

  it("maps paused/ready/ended to paused", () => {
    expect(toMediaSessionPlaybackState("paused")).toBe("paused");
    expect(toMediaSessionPlaybackState("ready")).toBe("paused");
    expect(toMediaSessionPlaybackState("ended")).toBe("paused");
  });
});

describe("MediaSessionController (M10.3: no anchor element -- MediaElementEngine's real <audio> element earns the session on its own)", () => {
  let ms: FakeMediaSession;

  function makeController(deps: MediaSessionDeps): MediaSessionController {
    return new MediaSessionController(deps, { navigatorImpl: { mediaSession: ms } });
  }

  it("registers handlers for play/pause/stop/previoustrack/nexttrack/seekbackward/seekforward, and NOT seekto", () => {
    ms = new FakeMediaSession();
    const { deps } = makeDeps();
    makeController(deps).attach();
    for (const action of ["play", "pause", "stop", "previoustrack", "nexttrack", "seekbackward", "seekforward"]) {
      expect(ms.handlers.has(action)).toBe(true);
    }
    expect(ms.handlers.has("seekto")).toBe(false);
  });

  it("dispatches play/pause/stop/previoustrack/nexttrack to the matching PlayerApi-shaped callback", () => {
    ms = new FakeMediaSession();
    const { deps, calls } = makeDeps();
    makeController(deps).attach();

    ms.fire("play");
    ms.fire("pause");
    ms.fire("stop");
    ms.fire("previoustrack");
    ms.fire("nexttrack");

    expect(calls.play).toEqual([true]);
    expect(calls.pause).toEqual([true]);
    expect(calls.stop).toEqual([true]);
    expect(calls.previoustrack).toEqual([true]);
    expect(calls.nexttrack).toEqual([true]);
  });

  it("seekbackward/seekforward pass through details.seekOffset when supplied", () => {
    ms = new FakeMediaSession();
    const { deps, calls } = makeDeps();
    makeController(deps).attach();

    ms.fire("seekbackward", { seekOffset: 5 });
    ms.fire("seekforward", { seekOffset: 30 });

    expect(calls.seekbackward).toEqual([5]);
    expect(calls.seekforward).toEqual([30]);
  });

  it("seekbackward/seekforward fall back to the default 10s offset with no details", () => {
    ms = new FakeMediaSession();
    const { deps, calls } = makeDeps();
    makeController(deps).attach();

    ms.fire("seekbackward", undefined);
    ms.fire("seekforward", {});

    expect(calls.seekbackward).toEqual([10]);
    expect(calls.seekforward).toEqual([10]);
  });

  it("seekbackward/seekforward honor a custom seekOffsetS default", () => {
    ms = new FakeMediaSession();
    const { deps, calls } = makeDeps();
    new MediaSessionController(deps, { navigatorImpl: { mediaSession: ms }, seekOffsetS: 15 }).attach();

    ms.fire("seekbackward", undefined);

    expect(calls.seekbackward).toEqual([15]);
  });

  it("attach() is idempotent -- a second call doesn't re-register (no error, no duplicate side effects)", () => {
    ms = new FakeMediaSession();
    const { deps, calls } = makeDeps();
    const controller = makeController(deps);
    controller.attach();
    controller.attach();
    ms.fire("play");
    expect(calls.play).toEqual([true]); // only one handler ever registered, not stacked
  });

  it("setPlaybackState mirrors into navigator.mediaSession.playbackState -- no element to drive anymore", () => {
    ms = new FakeMediaSession();
    const { deps } = makeDeps();
    const controller = makeController(deps);
    controller.attach();

    controller.setPlaybackState("playing");
    expect(ms.playbackState).toBe("playing");

    controller.setPlaybackState("paused");
    expect(ms.playbackState).toBe("paused");

    controller.setPlaybackState("none");
    expect(ms.playbackState).toBe("none");
  });

  it("setMetadata builds a MediaMetadata and assigns it; null clears it", () => {
    ms = new FakeMediaSession();
    class FakeMediaMetadata {
      title: string;
      artist: string;
      album: string;
      constructor(init: { title: string; artist: string; album: string }) {
        this.title = init.title;
        this.artist = init.artist;
        this.album = init.album;
      }
    }
    const originalMM = (globalThis as { MediaMetadata?: unknown }).MediaMetadata;
    (globalThis as { MediaMetadata?: unknown }).MediaMetadata = FakeMediaMetadata;
    try {
      const { deps } = makeDeps();
      const controller = makeController(deps);
      controller.attach();

      controller.setMetadata({ title: "Chapter 1", artist: "Some Book", album: "Kokoro · Heart" });
      expect(ms.metadata).toEqual({ title: "Chapter 1", artist: "Some Book", album: "Kokoro · Heart" });

      controller.setMetadata(null);
      expect(ms.metadata).toBeNull();
    } finally {
      (globalThis as { MediaMetadata?: unknown }).MediaMetadata = originalMM;
    }
  });

  it("setMetadata no-ops without throwing when MediaMetadata isn't available", () => {
    ms = new FakeMediaSession();
    const originalMM = (globalThis as { MediaMetadata?: unknown }).MediaMetadata;
    (globalThis as { MediaMetadata?: unknown }).MediaMetadata = undefined;
    try {
      const { deps } = makeDeps();
      const controller = makeController(deps);
      controller.attach();
      expect(() => controller.setMetadata({ title: "t", artist: "a", album: "b" })).not.toThrow();
    } finally {
      (globalThis as { MediaMetadata?: unknown }).MediaMetadata = originalMM;
    }
  });

  it("setPositionState clamps position into [0, duration] and passes playbackRate through", () => {
    ms = new FakeMediaSession();
    const { deps } = makeDeps();
    const controller = makeController(deps);
    controller.attach();

    controller.setPositionState({ duration: 10, position: 4, playbackRate: 1.5 });
    expect(ms.positionStateCalls.at(-1)).toEqual({ duration: 10, position: 4, playbackRate: 1.5 });

    controller.setPositionState({ duration: 10, position: 999, playbackRate: 1 });
    expect(ms.positionStateCalls.at(-1)).toEqual({ duration: 10, position: 10, playbackRate: 1 });

    controller.setPositionState({ duration: 10, position: -5, playbackRate: 1 });
    expect(ms.positionStateCalls.at(-1)).toEqual({ duration: 10, position: 0, playbackRate: 1 });
  });

  it("setPositionState(null) and a non-positive duration both clear position state (no-arg call)", () => {
    ms = new FakeMediaSession();
    const { deps } = makeDeps();
    const controller = makeController(deps);
    controller.attach();

    controller.setPositionState(null);
    expect(ms.positionStateCalls.at(-1)).toBeUndefined();

    controller.setPositionState({ duration: 0, position: 0, playbackRate: 1 });
    expect(ms.positionStateCalls.at(-1)).toBeUndefined();
  });

  it("setPositionState no-ops when the platform doesn't implement it", () => {
    const noPositionStateMs: MinimalMediaSession = {
      playbackState: "none",
      metadata: null,
      setActionHandler: () => {},
      // no setPositionState
    };
    const { deps } = makeDeps();
    const controller = new MediaSessionController(deps, { navigatorImpl: { mediaSession: noPositionStateMs } });
    controller.attach();
    expect(() => controller.setPositionState({ duration: 10, position: 1, playbackRate: 1 })).not.toThrow();
  });

  it("detach() clears every action handler and resets metadata/playbackState", () => {
    ms = new FakeMediaSession();
    const { deps } = makeDeps();
    const controller = makeController(deps);
    controller.attach();
    controller.setPlaybackState("playing");

    controller.detach();

    for (const action of ["play", "pause", "stop", "previoustrack", "nexttrack", "seekbackward", "seekforward"]) {
      expect(ms.handlers.get(action)).toBeNull();
    }
    expect(ms.metadata).toBeNull();
    expect(ms.playbackState).toBe("none");
  });

  it("never throws and does nothing when the navigator has no mediaSession", () => {
    const { deps, calls } = makeDeps();
    const controller = new MediaSessionController(deps, { navigatorImpl: {} });
    expect(() => controller.attach()).not.toThrow();
    expect(() => controller.setMetadata({ title: "t", artist: "a", album: "b" })).not.toThrow();
    expect(() => controller.setPlaybackState("playing")).not.toThrow();
    expect(() => controller.setPositionState({ duration: 1, position: 0, playbackRate: 1 })).not.toThrow();
    expect(() => controller.detach()).not.toThrow();
    // No mediaSession at all means nothing was ever wired up to fire.
    expect(calls.play).toEqual([]);
  });

  it("defaults to the global navigator without throwing when no opts are given", () => {
    const { deps } = makeDeps();
    const controller = new MediaSessionController(deps);
    expect(() => controller.attach()).not.toThrow();
    expect(() => controller.setPlaybackState("paused")).not.toThrow();
    expect(() => controller.detach()).not.toThrow();
  });
});
