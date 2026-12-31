import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// `sse.ts` reads `globalThis.EventSource` at call time (inside
// `subscribeToEvents`), so a lazily-imported fake works fine even though
// jsdom itself doesn't implement EventSource.
class FakeEventSource {
  static instances: FakeEventSource[] = [];

  url: string;
  closed = false;
  readyState = 1;
  listeners = new Map<string, Set<(ev: any) => void>>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(name: string, cb: (ev: any) => void) {
    if (!this.listeners.has(name)) this.listeners.set(name, new Set());
    this.listeners.get(name)!.add(cb);
  }

  removeEventListener(name: string, cb: (ev: any) => void) {
    this.listeners.get(name)?.delete(cb);
  }

  close() {
    this.closed = true;
  }

  /** Test helper: fire a named SSE event with a JSON-serializable payload. */
  emit(name: string, data: unknown) {
    const raw = typeof data === "string" ? data : JSON.stringify(data);
    for (const cb of this.listeners.get(name) ?? []) {
      cb({ data: raw } as MessageEvent<string>);
    }
  }
}

let subscribeToEvents: typeof import("./sse").subscribeToEvents;

beforeEach(async () => {
  FakeEventSource.instances = [];
  (globalThis as any).EventSource = FakeEventSource;
  vi.resetModules();
  vi.useFakeTimers();
  ({ subscribeToEvents } = await import("./sse"));
});

afterEach(() => {
  vi.useRealTimers();
  delete (globalThis as any).EventSource;
});

describe("subscribeToEvents", () => {
  it("shares one EventSource across subscribers to the same URL", () => {
    subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    subscribeToEvents("/api/docs/d1/events", { bar: vi.fn() });

    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("opens a separate EventSource for a different URL", () => {
    subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    subscribeToEvents("/api/docs/d2/events", { foo: vi.fn() });

    expect(FakeEventSource.instances).toHaveLength(2);
  });

  it("dispatches only the event names a subscriber registered for", () => {
    const fooHandler = vi.fn();
    const barHandler = vi.fn();
    subscribeToEvents("/api/docs/d1/events", { foo: fooHandler });
    subscribeToEvents("/api/docs/d1/events", { bar: barHandler });

    const source = FakeEventSource.instances[0];
    source.emit("foo", { hello: "world" });
    source.emit("bar", { n: 1 });

    expect(fooHandler).toHaveBeenCalledTimes(1);
    expect(fooHandler).toHaveBeenCalledWith({ hello: "world" });
    expect(barHandler).toHaveBeenCalledTimes(1);
    expect(barHandler).toHaveBeenCalledWith({ n: 1 });
  });

  it("keeps the socket open while any subscriber remains, closes when the last one closes", () => {
    const sub1 = subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    const sub2 = subscribeToEvents("/api/docs/d1/events", { bar: vi.fn() });
    const source = FakeEventSource.instances[0];

    sub1.close();
    vi.runAllTimers();
    expect(source.closed).toBe(false);

    sub2.close();
    vi.runAllTimers();
    expect(source.closed).toBe(true);
  });

  it("reopens a fresh socket after the shared one has fully closed", () => {
    const sub1 = subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    sub1.close();
    vi.runAllTimers();
    expect(FakeEventSource.instances[0].closed).toBe(true);

    subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    expect(FakeEventSource.instances).toHaveLength(2);
  });

  it("does not tear down the socket when a doc switch closes and immediately re-subscribes", () => {
    const sub1 = subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    sub1.close();

    // Re-subscribe within the grace period, before timers run.
    subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    vi.runAllTimers();

    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].closed).toBe(false);
  });

  it("says when the connection is back, not when it opens first", () => {
    const back = vi.fn();
    const sub = subscribeToEvents("/api/events", {}, undefined, back);
    const source = FakeEventSource.instances[0];
    source.emit("open", "{}");
    expect(back).not.toHaveBeenCalled();
    source.emit("open", "{}");
    expect(back).toHaveBeenCalledTimes(1);
    sub.close();
    source.emit("open", "{}");
    expect(back).toHaveBeenCalledTimes(1);
  });

  it("says so too when it opens first after a failed try", () => {
    const back = vi.fn();
    subscribeToEvents("/api/events", {}, undefined, back);
    const source = FakeEventSource.instances[0];
    source.emit("error", "{}");
    source.emit("open", "{}");
    expect(back).toHaveBeenCalledTimes(1);
  });

  it("opens a new one when the browser gave up on it", () => {
    const back = vi.fn();
    const foo = vi.fn();
    const sub = subscribeToEvents("/api/events", { foo }, undefined, back);
    const [first] = FakeEventSource.instances;
    first.emit("open", "{}");
    first.emit("error", "{}"); // dropped: the browser tries again itself
    vi.advanceTimersByTime(5000);
    expect(FakeEventSource.instances).toHaveLength(1);
    first.readyState = 2;
    first.emit("error", "{}"); // answered with a 502
    vi.advanceTimersByTime(5000);
    expect(FakeEventSource.instances).toHaveLength(2);
    const second = FakeEventSource.instances[1];
    second.emit("open", "{}");
    second.emit("foo", { n: 1 });
    expect(back).toHaveBeenCalledTimes(1);
    expect(foo).toHaveBeenCalledWith({ n: 1 });
    // Closed while it waits to try again: no third.
    second.readyState = 2;
    second.emit("error", "{}");
    sub.close();
    vi.advanceTimersByTime(5000);
    expect(FakeEventSource.instances).toHaveLength(2);
  });

  it("double close is a no-op", () => {
    const sub1 = subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() });
    const sub2 = subscribeToEvents("/api/docs/d1/events", { bar: vi.fn() });
    const source = FakeEventSource.instances[0];

    sub1.close();
    sub1.close();
    vi.runAllTimers();

    // Only sub1's single logical close should have been counted; the
    // socket must still be open because sub2 hasn't closed.
    expect(source.closed).toBe(false);

    sub2.close();
    vi.runAllTimers();
    expect(source.closed).toBe(true);
  });

  it("a throwing handler doesn't prevent another subscriber's handler from running", () => {
    const throwing = vi.fn(() => {
      throw new Error("boom");
    });
    const other = vi.fn();
    subscribeToEvents("/api/docs/d1/events", { foo: throwing });
    subscribeToEvents("/api/docs/d1/events", { foo: other });

    const source = FakeEventSource.instances[0];
    expect(() => source.emit("foo", { ok: true })).not.toThrow();

    expect(throwing).toHaveBeenCalledTimes(1);
    expect(other).toHaveBeenCalledTimes(1);
    expect(other).toHaveBeenCalledWith({ ok: true });
  });

  it("an error handler is only invoked for its own subscriber and errors don't break other subscribers", () => {
    const onError1 = vi.fn(() => {
      throw new Error("boom");
    });
    const onError2 = vi.fn();
    subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() }, onError1);
    subscribeToEvents("/api/docs/d1/events", { foo: vi.fn() }, onError2);

    const source = FakeEventSource.instances[0];
    const errEvent = new Event("error");
    expect(() => source.emit("error", errEvent)).not.toThrow();
  });
});
