import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createAnchorObjectUrl,
  MediaSessionController,
  needsMediaStreamRoute,
  toMediaSessionPlaybackState,
  type MediaSessionDeps,
  type MediaSessionPositionInput,
  type MinimalMediaSession,
  type NavigatorForMediaRouting,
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

class FakeAudioElement {
  src = "";
  /** Backing field for the `srcObject` accessor below -- a get/set pair
   * (rather than a plain field) so a test can tell an actual reassignment
   * apart from `setStream()`'s same-value no-op via `srcObjectAssignments`. */
  private _srcObject: unknown = null;
  /** Present (even when `null`) so `"srcObject" in el` -- the feature
   * detection `setStream()`/`destroyAudioElement()` use -- is true, same
   * as a real `HTMLMediaElement`. */
  get srcObject(): unknown {
    return this._srcObject;
  }
  set srcObject(v: unknown) {
    this._srcObject = v;
    this.srcObjectAssignments++;
  }
  srcObjectAssignments = 0;
  loop = false;
  preload = "";
  style: Record<string, string> = {};
  playCalls = 0;
  pauseCalls = 0;
  removed = false;
  attributes: Record<string, string> = {};

  setAttribute(name: string, value: string): void {
    this.attributes[name] = value;
  }

  removeAttribute(name: string): void {
    delete this.attributes[name];
    if (name === "src") this.src = "";
  }

  load(): void {}

  play(): Promise<void> {
    this.playCalls++;
    return Promise.resolve();
  }

  pause(): void {
    this.pauseCalls++;
  }

  remove(): void {
    this.removed = true;
  }
}

class FakeDocument {
  appended: FakeAudioElement[] = [];
  body = {
    appendChild: (el: FakeAudioElement) => {
      this.appended.push(el);
    },
  };

  createElement(tag: string): FakeAudioElement {
    if (tag !== "audio") throw new Error(`unexpected createElement(${tag})`);
    return new FakeAudioElement();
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

describe("MediaSessionController", () => {
  let ms: FakeMediaSession;
  let doc: FakeDocument;

  beforeEach(() => {
    ms = new FakeMediaSession();
    doc = new FakeDocument();
  });

  function makeController(deps: MediaSessionDeps, anchorUrl: string | null = "blob:anchor") {
    return new MediaSessionController(deps, {
      navigatorImpl: { mediaSession: ms },
      documentImpl: doc as unknown as Document,
      anchorUrlFactory: () => anchorUrl,
    });
  }

  it("registers handlers for play/pause/stop/previoustrack/nexttrack/seekbackward/seekforward, and NOT seekto", () => {
    const { deps } = makeDeps();
    makeController(deps).attach();
    for (const action of ["play", "pause", "stop", "previoustrack", "nexttrack", "seekbackward", "seekforward"]) {
      expect(ms.handlers.has(action)).toBe(true);
    }
    expect(ms.handlers.has("seekto")).toBe(false);
  });

  it("dispatches play/pause/stop/previoustrack/nexttrack to the matching PlayerApi-shaped callback", () => {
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
    const { deps, calls } = makeDeps();
    makeController(deps).attach();

    ms.fire("seekbackward", { seekOffset: 5 });
    ms.fire("seekforward", { seekOffset: 30 });

    expect(calls.seekbackward).toEqual([5]);
    expect(calls.seekforward).toEqual([30]);
  });

  it("seekbackward/seekforward fall back to the default 10s offset with no details", () => {
    const { deps, calls } = makeDeps();
    makeController(deps).attach();

    ms.fire("seekbackward", undefined);
    ms.fire("seekforward", {});

    expect(calls.seekbackward).toEqual([10]);
    expect(calls.seekforward).toEqual([10]);
  });

  it("seekbackward/seekforward honor a custom seekOffsetS default", () => {
    const { deps, calls } = makeDeps();
    new MediaSessionController(deps, {
      navigatorImpl: { mediaSession: ms },
      documentImpl: doc as unknown as Document,
      seekOffsetS: 15,
    }).attach();

    ms.fire("seekbackward", undefined);

    expect(calls.seekbackward).toEqual([15]);
  });

  it("attach() mounts exactly one hidden <audio> element, looping the anchor clip", () => {
    const { deps } = makeDeps();
    makeController(deps).attach();
    expect(doc.appended.length).toBe(1);
    const el = doc.appended[0];
    expect(el.src).toBe("blob:anchor");
    // `loop` is what keeps the session alive past the clip's 15s: a media
    // element that runs to its end is no longer playing, and the OS drops
    // the session with it.
    expect(el.loop).toBe(true);
  });

  it("attach() is idempotent -- a second call doesn't re-register handlers or add a second <audio>", () => {
    const { deps } = makeDeps();
    const controller = makeController(deps);
    controller.attach();
    controller.attach();
    expect(doc.appended.length).toBe(1);
  });

  it("setPlaybackState('playing') plays the hidden element and mirrors playbackState; 'paused' pauses it", () => {
    const { deps } = makeDeps();
    const controller = makeController(deps);
    controller.attach();
    const el = doc.appended[0];

    controller.setPlaybackState("playing");
    expect(ms.playbackState).toBe("playing");
    expect(el.playCalls).toBe(1);

    controller.setPlaybackState("paused");
    expect(ms.playbackState).toBe("paused");
    expect(el.pauseCalls).toBe(1);
  });

  it("setPlaybackState treats 'none' like paused for the hidden element", () => {
    const { deps } = makeDeps();
    const controller = makeController(deps);
    controller.attach();
    const el = doc.appended[0];

    controller.setPlaybackState("playing");
    controller.setPlaybackState("none");
    expect(ms.playbackState).toBe("none");
    expect(el.pauseCalls).toBe(1);
  });

  describe("the anchor element", () => {
    // What this element plays is the whole reason the OS integration
    // works at all -- see `mediaSession.ts`'s module docstring for the
    // measurements behind each of these.
    it("is created with a source before the first setPlaybackState('playing')", () => {
      const { deps } = makeDeps();
      const controller = makeController(deps);
      controller.attach();
      const el = doc.appended[0];

      controller.setPlaybackState("playing");

      expect(el.src).toBe("blob:anchor");
      expect(el.playCalls).toBe(1);
    });

    it("is paused, not torn down, when playback stops -- so a headset can still resume", () => {
      const { deps } = makeDeps();
      const controller = makeController(deps);
      controller.attach();
      const el = doc.appended[0];

      controller.setPlaybackState("playing");
      controller.setPlaybackState("paused");

      expect(el.pauseCalls).toBe(1);
      expect(el.removed).toBe(false);
      expect(el.src).toBe("blob:anchor");
      // Still mounted and still the page's media element, which is what
      // keeps the OS session registered (as "paused") and delivers the
      // next `play` action to our handler.
      expect(doc.appended.length).toBe(1);
    });

    it("replays the same element on resume rather than mounting a second one", () => {
      const { deps } = makeDeps();
      const controller = makeController(deps);
      controller.attach();
      const el = doc.appended[0];

      controller.setPlaybackState("playing");
      controller.setPlaybackState("paused");
      controller.setPlaybackState("playing");

      expect(doc.appended.length).toBe(1);
      expect(el.playCalls).toBe(2);
    });

    it("still mounts and plays when the anchor clip can't be generated", () => {
      const { deps } = makeDeps();
      const controller = makeController(deps, null);
      controller.attach();
      const el = doc.appended[0];

      expect(el.src).toBe("");
      // No source means no media session, but nothing here may throw --
      // the app's own playback must be unaffected either way.
      expect(() => controller.setPlaybackState("playing")).not.toThrow();
      expect(el.playCalls).toBe(1);
    });

    it("never mounts anything when there's no mediaSession", () => {
      const { deps } = makeDeps();
      const controller = new MediaSessionController(deps, {
        navigatorImpl: {},
        documentImpl: doc as unknown as Document,
        anchorUrlFactory: () => "blob:anchor",
      });
      controller.attach();
      expect(() => controller.setPlaybackState("playing")).not.toThrow();
      expect(doc.appended.length).toBe(0);
    });
  });

  describe("createAnchorObjectUrl", () => {
    it("builds a WAV blob and hands back an object URL", () => {
      let blob: Blob | undefined;
      vi.stubGlobal("URL", {
        createObjectURL: (b: Blob) => {
          blob = b;
          return "blob:generated";
        },
        revokeObjectURL: () => {},
      });

      expect(createAnchorObjectUrl()).toBe("blob:generated");
      expect(blob?.type).toBe("audio/wav");
      // 15s of 8 kHz mono 16-bit PCM, plus a 44-byte WAV header. The
      // clip has to be long enough to clear Chrome's ~5s minimum for
      // media-session eligibility.
      expect(blob?.size).toBe(44 + 15 * 8000 * 2);
    });

    it("returns null rather than throwing where object URLs aren't available", () => {
      vi.stubGlobal("URL", {});
      expect(createAnchorObjectUrl()).toBeNull();
    });
  });

  it("setMetadata builds a MediaMetadata and assigns it; null clears it", () => {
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
    vi.stubGlobal("MediaMetadata", FakeMediaMetadata);
    try {
      const { deps } = makeDeps();
      const controller = makeController(deps);
      controller.attach();

      controller.setMetadata({ title: "Chapter 1", artist: "Some Book", album: "Kokoro · Heart" });
      expect(ms.metadata).toEqual({ title: "Chapter 1", artist: "Some Book", album: "Kokoro · Heart" });

      controller.setMetadata(null);
      expect(ms.metadata).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("setMetadata no-ops without throwing when MediaMetadata isn't available", () => {
    vi.stubGlobal("MediaMetadata", undefined);
    try {
      const { deps } = makeDeps();
      const controller = makeController(deps);
      controller.attach();
      expect(() => controller.setMetadata({ title: "t", artist: "a", album: "b" })).not.toThrow();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("setPositionState clamps position into [0, duration] and passes playbackRate through", () => {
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
    const controller = new MediaSessionController(deps, {
      navigatorImpl: { mediaSession: noPositionStateMs },
      documentImpl: doc as unknown as Document,
    });
    controller.attach();
    expect(() => controller.setPositionState({ duration: 10, position: 1, playbackRate: 1 })).not.toThrow();
  });

  it("detach() clears every action handler, resets metadata/playbackState, and removes the hidden audio element", () => {
    const { deps } = makeDeps();
    const revoked: string[] = [];
    vi.stubGlobal("URL", { createObjectURL: () => "blob:anchor", revokeObjectURL: (u: string) => revoked.push(u) });
    const controller = makeController(deps);
    controller.attach();
    const el = doc.appended[0];
    controller.setPlaybackState("playing");

    controller.detach();

    for (const action of ["play", "pause", "stop", "previoustrack", "nexttrack", "seekbackward", "seekforward"]) {
      expect(ms.handlers.get(action)).toBeNull();
    }
    expect(ms.metadata).toBeNull();
    expect(ms.playbackState).toBe("none");
    expect(el.pauseCalls).toBeGreaterThanOrEqual(1);
    expect(el.removed).toBe(true);
    expect(revoked).toEqual(["blob:anchor"]);
  });

  it("never throws and does nothing when the navigator has no mediaSession", () => {
    const { deps, calls } = makeDeps();
    const controller = new MediaSessionController(deps, {
      navigatorImpl: {},
      documentImpl: doc as unknown as Document,
    });
    expect(() => controller.attach()).not.toThrow();
    expect(() => controller.setMetadata({ title: "t", artist: "a", album: "b" })).not.toThrow();
    expect(() => controller.setPlaybackState("playing")).not.toThrow();
    expect(() => controller.setPositionState({ duration: 1, position: 0, playbackRate: 1 })).not.toThrow();
    expect(() => controller.detach()).not.toThrow();
    // No mediaSession at all means nothing was ever wired up to fire.
    expect(doc.appended.length).toBe(0);
    expect(calls.play).toEqual([]);
  });

  it("defaults to the global navigator/document without throwing when no opts are given", () => {
    const { deps } = makeDeps();
    const controller = new MediaSessionController(deps);
    expect(() => controller.attach()).not.toThrow();
    expect(() => controller.setPlaybackState("paused")).not.toThrow();
    expect(() => controller.detach()).not.toThrow();
  });

  describe("M9: the MediaStream route (Chrome-on-Android) vs. the inaudible-anchor route (everything else)", () => {
    /** A Chromium-mobile-shaped `navigator` -- the one combination
     * `needsMediaStreamRoute()` routes through MediaStream. */
    function chromeAndroidNavigatorImpl(): NavigatorForMediaRouting {
      return { mediaSession: ms, userAgentData: { mobile: true } };
    }

    function makeStreamRouteController(deps: MediaSessionDeps): MediaSessionController {
      return new MediaSessionController(deps, {
        navigatorImpl: chromeAndroidNavigatorImpl(),
        documentImpl: doc as unknown as Document,
        anchorUrlFactory: () => "blob:anchor",
      });
    }

    it("usesMediaStreamRoute() is true only when both mediaSession is supported AND the platform signal says so", () => {
      const { deps } = makeDeps();
      expect(makeStreamRouteController(deps).usesMediaStreamRoute()).toBe(true);
      // Same platform signal, but no navigator.mediaSession at all -- see
      // needsMediaStreamRoute()'s docstring: no session to earn/keep means
      // there is nothing to gain from the extra moving parts, so this
      // always answers false regardless of the UA signal.
      const noSessionController = new MediaSessionController(deps, {
        navigatorImpl: { userAgentData: { mobile: true } },
        documentImpl: doc as unknown as Document,
      });
      expect(noSessionController.usesMediaStreamRoute()).toBe(false);
      // The existing (Firefox-shaped) fakes used throughout this file
      // never set userAgentData/userAgent, so they stay on the anchor
      // route -- the default this file's other tests all rely on.
      expect(makeController(deps).usesMediaStreamRoute()).toBe(false);
    });

    it("on the MediaStream route, the anchor element gets NO src from anchorUrlFactory -- it waits for setStream()", () => {
      const { deps } = makeDeps();
      const controller = makeStreamRouteController(deps);
      controller.attach();
      const el = doc.appended[0];
      expect(el.src).toBe("");
    });

    it("setStream() assigns the engine's real stream as srcObject, and setPlaybackState('playing') still plays the element", () => {
      const { deps } = makeDeps();
      const controller = makeStreamRouteController(deps);
      controller.attach();
      const el = doc.appended[0];
      const stream = {} as MediaStream;

      controller.setStream(stream);
      expect(el.srcObject).toBe(stream);

      controller.setPlaybackState("playing");
      expect(el.playCalls).toBe(1);
    });

    it("setStream() is a no-op when handed the same stream twice -- avoids an audible reassignment hiccup", () => {
      const { deps } = makeDeps();
      const controller = makeStreamRouteController(deps);
      controller.attach();
      const el = doc.appended[0];
      const stream = {} as MediaStream;

      controller.setStream(stream);
      const assignmentsAfterFirst = el.srcObjectAssignments;
      controller.setStream(stream);
      expect(el.srcObjectAssignments).toBe(assignmentsAfterFirst);

      const otherStream = {} as MediaStream;
      controller.setStream(otherStream);
      expect(el.srcObjectAssignments).toBeGreaterThan(assignmentsAfterFirst);
      expect(el.srcObject).toBe(otherStream);
    });

    it("setStream() is a no-op on the default (inaudible-anchor) route -- never disturbs the generated clip's src", () => {
      const { deps } = makeDeps();
      const controller = makeController(deps); // no userAgentData/userAgent -- anchor route
      controller.attach();
      const el = doc.appended[0];
      expect(el.src).toBe("blob:anchor");

      controller.setStream({} as MediaStream);

      expect(el.src).toBe("blob:anchor");
      expect(el.srcObjectAssignments).toBe(0);
    });

    it("detach() releases the stream reference (srcObject cleared) alongside the usual teardown", () => {
      const { deps } = makeDeps();
      const controller = makeStreamRouteController(deps);
      controller.attach();
      const el = doc.appended[0];
      controller.setStream({} as MediaStream);

      controller.detach();

      expect(el.srcObject).toBeNull();
      expect(el.removed).toBe(true);
    });

    it("still mounts and plays (audibly, if the stream is ever assigned) even before setStream() is ever called -- degraded, never broken", () => {
      const { deps } = makeDeps();
      const controller = makeStreamRouteController(deps);
      controller.attach();

      expect(() => controller.setPlaybackState("playing")).not.toThrow();
      const el = doc.appended[0];
      expect(el.playCalls).toBe(1);
    });
  });
});

describe("needsMediaStreamRoute (M9: which of the two routes above a browser gets)", () => {
  const withSession: MinimalMediaSession = {
    playbackState: "none",
    metadata: null,
    setActionHandler: () => {},
  };

  it("is false with no navigator.mediaSession at all, regardless of any platform signal -- nothing to earn/keep either way", () => {
    expect(needsMediaStreamRoute(undefined)).toBe(false);
    expect(needsMediaStreamRoute({ userAgentData: { mobile: true } })).toBe(false);
    expect(
      needsMediaStreamRoute({ userAgent: "Mozilla/5.0 (Linux; Android 14) Chrome/120.0 Mobile Safari" }),
    ).toBe(false);
  });

  it("is true for a Chromium browser whose Client Hints report mobile: true", () => {
    expect(needsMediaStreamRoute({ mediaSession: withSession, userAgentData: { mobile: true } })).toBe(true);
  });

  it("is false for a Chromium browser whose Client Hints report mobile: false (desktop Chrome)", () => {
    expect(needsMediaStreamRoute({ mediaSession: withSession, userAgentData: { mobile: false } })).toBe(false);
  });

  it("Client Hints, where present, take priority over the UA string fallback", () => {
    // A userAgent string that would otherwise match the Android+Chrome
    // fallback, but userAgentData.mobile explicitly says false -- the
    // browser's own structured assertion wins.
    expect(
      needsMediaStreamRoute({
        mediaSession: withSession,
        userAgentData: { mobile: false },
        userAgent: "Mozilla/5.0 (Linux; Android 14) Chrome/120.0 Mobile Safari",
      }),
    ).toBe(false);
  });

  it("falls back to a narrow UA string check when Client Hints aren't available: Android AND Chrome/ both required", () => {
    expect(
      needsMediaStreamRoute({
        mediaSession: withSession,
        userAgent: "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/120.0.0.0 Mobile Safari/537.36",
      }),
    ).toBe(true);
  });

  it("the UA fallback does NOT match Firefox for Android -- a real browser this route isn't measured against, so it stays on the default path", () => {
    expect(
      needsMediaStreamRoute({
        mediaSession: withSession,
        userAgent: "Mozilla/5.0 (Android 14; Mobile; rv:130.0) Gecko/130.0 Firefox/130.0",
      }),
    ).toBe(false);
  });

  it("the UA fallback does NOT match desktop Chrome -- Android is required, not just the Chrome/ token", () => {
    expect(
      needsMediaStreamRoute({
        mediaSession: withSession,
        userAgent:
          "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
      }),
    ).toBe(false);
  });

  it("with no Client Hints and no userAgent string at all, falls back to false", () => {
    expect(needsMediaStreamRoute({ mediaSession: withSession })).toBe(false);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});
