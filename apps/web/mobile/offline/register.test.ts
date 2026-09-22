/**
 * `register.ts`'s update/reload contract, exercised against a hand-rolled
 * fake `navigator.serviceWorker` (a real `EventTarget` subclass, so the
 * `controllerchange` listener register.ts attaches can be driven with a
 * plain `dispatchEvent(new Event("controllerchange"))` rather than
 * capturing listeners by hand the way `sw.test.ts` has to for `self`,
 * which isn't a real `EventTarget`). `window.location.reload` is
 * non-configurable under this repo's jsdom (see `main-mobile.test.tsx`'s
 * comment for the same trick), so it's replaced wholesale rather than
 * `vi.spyOn`'d.
 *
 * `registerServiceWorker`'s module-level `registerPromise`/
 * `reloadedForUpdate` guards mean the module only ever does its real work
 * once per import -- `vi.resetModules()` plus a fresh dynamic `import()`
 * per test (mirroring `sw.test.ts`'s own pattern) is what gives every
 * test a clean slate.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

class FakeServiceWorker {
  postMessage = vi.fn();
}

class FakeRegistration {
  waiting: FakeServiceWorker | null = null;
}

/** A real `EventTarget` so `addEventListener("controllerchange", ...)` /
 * `dispatchEvent(...)` behave exactly like the browser API `register.ts`
 * is written against -- no hand-rolled listener capture needed. */
class FakeServiceWorkerContainer extends EventTarget {
  controller: unknown = null;
  register = vi.fn(async (_url: string, _opts: unknown) => this.registration);

  constructor(public registration: FakeRegistration) {
    super();
  }
}

let reloadSpy: ReturnType<typeof vi.fn>;
let container: FakeServiceWorkerContainer;
let registration: FakeRegistration;
let register: typeof import("./register");

beforeEach(async () => {
  vi.resetModules();

  registration = new FakeRegistration();
  container = new FakeServiceWorkerContainer(registration);
  Object.defineProperty(navigator, "serviceWorker", {
    value: container,
    configurable: true,
  });

  // See file comment: jsdom's `window.location.reload` can't be
  // `vi.spyOn`'d directly (non-configurable), so the whole `location`
  // object is replaced with a writable/configurable stand-in.
  reloadSpy = vi.fn();
  Object.defineProperty(window, "location", {
    value: { ...window.location, reload: reloadSpy },
    writable: true,
    configurable: true,
  });

  register = await import("./register");
});

afterEach(() => {
  delete (navigator as unknown as { serviceWorker?: unknown }).serviceWorker;
  delete (navigator as unknown as { storage?: unknown }).storage;
});

function fireControllerChange(): void {
  container.dispatchEvent(new Event("controllerchange"));
}

describe("registerServiceWorker / controllerchange", () => {
  it("the very first controllerchange (no prior controller) does not reload -- there is nothing to update FROM", async () => {
    // `container.controller` stays null throughout: this models the
    // first-ever install, where `clients.claim()` hands this page a
    // controller for the first time.
    await register.registerServiceWorker();
    fireControllerChange();

    expect(reloadSpy).not.toHaveBeenCalled();
  });

  it("a later controllerchange (page already had a controller) reloads exactly once, when the predicate says it's safe", async () => {
    container.controller = {}; // already controlled -- an ordinary repeat visit
    await register.registerServiceWorker({ shouldDeferReload: () => false });

    fireControllerChange();
    expect(reloadSpy).toHaveBeenCalledTimes(1);

    // A second controllerchange (shouldn't happen, but nothing stops the
    // browser from firing one) must not reload a second time.
    fireControllerChange();
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });

  it("with no shouldDeferReload given at all, a genuine update still reloads immediately (the default is to apply, not to wait)", async () => {
    container.controller = {};
    await register.registerServiceWorker();

    fireControllerChange();
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });

  it("does NOT reload when shouldDeferReload() returns true -- onUpdateAvailable fires instead", async () => {
    container.controller = {};
    const onUpdateAvailable = vi.fn();
    await register.registerServiceWorker({
      shouldDeferReload: () => true,
      onUpdateAvailable,
    });

    fireControllerChange();

    expect(reloadSpy).not.toHaveBeenCalled();
    expect(onUpdateAvailable).toHaveBeenCalledTimes(1);
    expect(onUpdateAvailable).toHaveBeenCalledWith(registration);
  });

  it("applyUpdate() finishes a deferred update by reloading, exactly once", async () => {
    container.controller = {};
    await register.registerServiceWorker({ shouldDeferReload: () => true });
    fireControllerChange();
    expect(reloadSpy).not.toHaveBeenCalled();

    register.applyUpdate(registration as unknown as ServiceWorkerRegistration);
    expect(reloadSpy).toHaveBeenCalledTimes(1);

    // Idempotent -- a second click (or a stray extra call) must not
    // reload twice.
    register.applyUpdate(registration as unknown as ServiceWorkerRegistration);
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });

  it("applyUpdate() also posts the legacy skipWaiting message when a worker happens to be in registration.waiting (defensive fallback)", async () => {
    container.controller = {};
    await register.registerServiceWorker({ shouldDeferReload: () => true });
    fireControllerChange();

    const waiting = new FakeServiceWorker();
    registration.waiting = waiting;
    register.applyUpdate(registration as unknown as ServiceWorkerRegistration);

    expect(waiting.postMessage).toHaveBeenCalledWith({ type: "skipWaiting" });
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });
});

describe("registerServiceWorker idempotency", () => {
  it("calling it twice in quick succession (StrictMode double-invoke) registers exactly once and shares one result", async () => {
    const first = register.registerServiceWorker();
    const second = register.registerServiceWorker();

    const [firstResult, secondResult] = await Promise.all([first, second]);
    expect(firstResult).toBe(secondResult);
    expect(container.register).toHaveBeenCalledTimes(1);
  });

  it("a double registration only ever attaches one controllerchange listener -- a genuine update still reloads exactly once", async () => {
    container.controller = {};
    await Promise.all([register.registerServiceWorker(), register.registerServiceWorker()]);

    fireControllerChange();
    expect(reloadSpy).toHaveBeenCalledTimes(1);
  });
});

describe("registerServiceWorker result", () => {
  it("resolves with the registration and reports storage persistence", async () => {
    Object.defineProperty(navigator, "storage", {
      value: { persist: async () => true },
      configurable: true,
    });
    const result = await register.registerServiceWorker();
    expect(result.registration).toBe(registration);
    expect(result.persisted).toBe(true);
  });

  it("rejects when navigator.serviceWorker is unavailable", async () => {
    delete (navigator as unknown as { serviceWorker?: unknown }).serviceWorker;
    await expect(register.registerServiceWorker()).rejects.toThrow(/serviceWorker/);
  });
});
