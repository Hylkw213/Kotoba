import { beforeEach, describe, expect, it } from "vitest";
import { TabLock, type PlayMessage } from "./tabLock";

/** In-memory fake `BroadcastChannel`: instances constructed with the same
 * `name` see each other's `postMessage` calls (mirroring how real tabs on
 * the same origin share a channel), but never their own. */
class FakeBroadcastChannel {
  static channels = new Map<string, Set<FakeBroadcastChannel>>();
  onmessage: ((evt: MessageEvent<PlayMessage>) => void) | null = null;
  private closed = false;

  constructor(public name: string) {
    let set = FakeBroadcastChannel.channels.get(name);
    if (!set) {
      set = new Set();
      FakeBroadcastChannel.channels.set(name, set);
    }
    set.add(this);
  }

  postMessage(data: PlayMessage): void {
    if (this.closed) throw new Error("channel is closed");
    const set = FakeBroadcastChannel.channels.get(this.name);
    if (!set) return;
    for (const other of set) {
      if (other === this || other.closed) continue;
      other.onmessage?.({ data } as MessageEvent<PlayMessage>);
    }
  }

  close(): void {
    this.closed = true;
    FakeBroadcastChannel.channels.get(this.name)?.delete(this);
  }
}

describe("TabLock", () => {
  beforeEach(() => {
    FakeBroadcastChannel.channels.clear();
  });

  it("another tab's announcePlay triggers this tab's onForcePause with the doc id", () => {
    const pausedDocIds: string[] = [];
    const tabA = new TabLock({
      tabId: "tabA",
      onForcePause: () => {
        throw new Error("tabA should never be told to pause itself");
      },
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });
    const tabB = new TabLock({
      tabId: "tabB",
      onForcePause: (docId) => pausedDocIds.push(docId),
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });

    tabA.announcePlay("doc-1");

    expect(pausedDocIds).toEqual(["doc-1"]);
    tabB.destroy();
    tabA.destroy();
  });

  it("a tab never triggers its own onForcePause (tabId self-filter)", () => {
    let selfPauseCount = 0;
    const tab = new TabLock({
      tabId: "solo",
      onForcePause: () => {
        selfPauseCount++;
      },
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });

    tab.announcePlay("doc-1");

    expect(selfPauseCount).toBe(0);
    tab.destroy();
  });

  it("multiple other tabs all receive the announcement", () => {
    const paused: Array<{ who: string; docId: string }> = [];
    const player = new TabLock({
      tabId: "player",
      onForcePause: () => {
        throw new Error("the announcing tab should not pause itself");
      },
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });
    const listener1 = new TabLock({
      tabId: "l1",
      onForcePause: (docId) => paused.push({ who: "l1", docId }),
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });
    const listener2 = new TabLock({
      tabId: "l2",
      onForcePause: (docId) => paused.push({ who: "l2", docId }),
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });

    player.announcePlay("doc-42");

    expect(paused).toEqual([
      { who: "l1", docId: "doc-42" },
      { who: "l2", docId: "doc-42" },
    ]);
    player.destroy();
    listener1.destroy();
    listener2.destroy();
  });

  it("destroy() stops receiving further broadcasts", () => {
    const pausedDocIds: string[] = [];
    const tabA = new TabLock({
      tabId: "tabA",
      onForcePause: () => {},
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });
    const tabB = new TabLock({
      tabId: "tabB",
      onForcePause: (docId) => pausedDocIds.push(docId),
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });

    tabB.destroy();
    tabA.announcePlay("doc-1");

    expect(pausedDocIds).toEqual([]);
    tabA.destroy();
  });

  it("distinct channel names don't cross-talk", () => {
    const pausedDocIds: string[] = [];
    const tabA = new TabLock({
      tabId: "tabA",
      channelName: "player-alpha",
      onForcePause: () => {},
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });
    const tabB = new TabLock({
      tabId: "tabB",
      channelName: "player-beta",
      onForcePause: (docId) => pausedDocIds.push(docId),
      BroadcastChannelImpl: FakeBroadcastChannel as unknown as typeof BroadcastChannel,
    });

    tabA.announcePlay("doc-1");

    expect(pausedDocIds).toEqual([]);
    tabA.destroy();
    tabB.destroy();
  });

  it("degrades to a silent no-op (never throws) when the channel can't be constructed", () => {
    // Simulates an environment where `BroadcastChannel` construction is
    // blocked/unsupported -- the lock must disable itself rather than take
    // down the player.
    class ThrowingBroadcastChannel {
      constructor() {
        throw new Error("blocked");
      }
      postMessage(): void {}
      close(): void {}
    }
    let called = false;
    const tab = new TabLock({
      onForcePause: () => {
        called = true;
      },
      BroadcastChannelImpl: ThrowingBroadcastChannel as unknown as typeof BroadcastChannel,
    });
    expect(() => tab.announcePlay("doc-1")).not.toThrow();
    expect(() => tab.destroy()).not.toThrow();
    expect(called).toBe(false);
  });
});
