/**
 * Service-worker registration. The ONLY thing that installs `dist/sw.js`
 * (see `vite.config.ts` / `mobile/sw.ts`) is a call to
 * `registerServiceWorker()`, and the only caller is the mounted mobile
 * shell (`shell/MobileApp.tsx`) when `mobile/entry.ts`'s `selectShell`
 * decides cases 1/2 apply. The desktop app never calls this at all, so it
 * never has a service worker, full stop -- that's what confines the
 * deploy-staleness cost (see the M7 plan's "Where it will leak") to the
 * phone.
 *
 * Idempotency: `main-mobile.tsx` renders its React tree under
 * `<StrictMode>`, which in dev double-invokes effects -- so whatever
 * calls this (a mount effect) may call it twice in quick succession.
 * `navigator.serviceWorker.register()` itself is idempotent (repeat
 * calls with the same script URL just resolve to the existing
 * registration), but OUR listener setup below is not idempotent by
 * default -- attaching a `controllerchange` listener twice would fire
 * the reload/update logic twice. `registerPromise` is the guard: the
 * real work in `doRegister` runs exactly once no matter how many times
 * `registerServiceWorker` is called, and every caller gets the same
 * promise/result.
 */

import type { ClientToSwMessage } from "./protocol";

export interface RegisterResult {
  registration: ServiceWorkerRegistration;
  /** Result of `navigator.storage.persist()`. `false` (a refusal, or the
   * API being unavailable) is worth surfacing in the UI: without
   * persistence, Chrome can evict every downloaded book under storage
   * pressure with no warning -- discovered mid-flight, not on the
   * ground, which is exactly the failure this milestone exists to
   * prevent. */
  persisted: boolean;
}

export interface RegisterCallbacks {
  /**
   * Fired when a new worker has ALREADY taken over this page in the
   * background -- `sw.ts`'s `install` handler activates every update
   * unconditionally now, not just the first ever install -- but
   * reloading THIS page right now was deferred because `shouldDeferReload`
   * (below) said it would be disruptive. Render this as a "new version
   * ready -- reload" affordance; call `applyUpdate()` in direct response
   * to the user accepting it.
   */
  onUpdateAvailable?: (registration: ServiceWorkerRegistration) => void;

  /**
   * Asked, every time `controllerchange` fires for a genuine update (see
   * the listener below for exactly what that excludes), whether
   * reloading this page right this moment would be disruptive -- e.g.
   * audio actually playing. Returning `true` defers the reload (see
   * `onUpdateAvailable` above) instead of applying it immediately.
   *
   * Injected rather than this file reaching into app state itself: this
   * module has no business knowing what "busy" means for whatever shell
   * calls it, and stays testable (`register.test.ts`) with nothing but a
   * fake `navigator.serviceWorker`, no store/React involved at all. Omit
   * it (or always return `false`) to reload immediately every time --
   * this file has no opinion of its own on when reloading is safe; that
   * judgment call belongs to the caller.
   */
  shouldDeferReload?: () => boolean;
}

let registerPromise: Promise<RegisterResult> | null = null;

// Guards against reloading more than once for the same update -- a
// second qualifying `controllerchange` (shouldn't happen, but nothing
// stops one from firing in the brief window before a first reload
// actually completes) or a stray `applyUpdate()` call after the deferred
// reload already fired some other way.
let reloadedForUpdate = false;

export function registerServiceWorker(callbacks: RegisterCallbacks = {}): Promise<RegisterResult> {
  if (!registerPromise) registerPromise = doRegister(callbacks);
  return registerPromise;
}

/**
 * Finishes a reload that `shouldDeferReload` held back -- call this only
 * in direct response to the user accepting the "new version" prompt
 * (`RegisterCallbacks.onUpdateAvailable`).
 *
 * By the time this is ever reachable, the new worker is ALREADY this
 * page's active controller: `sw.ts`'s `install` handler calls
 * `skipWaiting()` unconditionally now, so there is no more "worker
 * parked in `registration.waiting`, waiting for permission to activate"
 * state for this function to unblock -- the browser did that part
 * itself, automatically, the moment the new version finished installing.
 * The only thing actually left undone is reloading THIS page so it runs
 * under that already-active worker instead of the stale in-memory one it
 * booted with, which is exactly what was deferred.
 *
 * The `registration.waiting` postMessage below is kept as a defensive
 * fallback, not the primary mechanism: if some future change (or a
 * browser quirk) ever does leave a worker genuinely waiting, this still
 * nudges it the old way too. Harmless otherwise -- `self.skipWaiting()`
 * on an already-active worker is a no-op (see `sw.ts`'s `message`
 * handler).
 */
export function applyUpdate(registration: ServiceWorkerRegistration): void {
  const waiting = registration.waiting;
  if (waiting) {
    const message: ClientToSwMessage = { type: "skipWaiting" };
    waiting.postMessage(message);
  }
  reloadOnce();
}

function reloadOnce(): void {
  if (reloadedForUpdate) return;
  reloadedForUpdate = true;
  window.location.reload();
}

async function doRegister(callbacks: RegisterCallbacks): Promise<RegisterResult> {
  if (!("serviceWorker" in navigator)) {
    throw new Error("navigator.serviceWorker is unavailable (not a supported browser/secure context)");
  }

  // Whether THIS page has ever been controlled by a service worker
  // during this page load -- either already true the instant this script
  // runs (an ordinary repeat visit: the browser sets `.controller` for a
  // navigation served through an already-active worker, before any page
  // script executes) or becoming true at the FIRST `controllerchange`
  // this page load ever sees.
  //
  // That first transition -- no controller to some controller -- also
  // happens on a brand new install (see `sw.ts`'s `activate` handler:
  // `clients.claim()` hands this very page, which registered the worker
  // that's now activating, to it immediately rather than waiting for the
  // next navigation). But a fresh install isn't an UPDATE: there was no
  // previous version controlling this page for the new one to replace,
  // so there's nothing to reload away from. Every `controllerchange`
  // AFTER that first one, by contrast, is a real handover from a
  // previously-active worker to a newly-active one -- the only case
  // reloading (or deferring a reload) ever makes sense for.
  let hasBeenControlled = navigator.serviceWorker.controller != null;

  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!hasBeenControlled) {
      // The page's first-ever controller, not an update -- see above.
      hasBeenControlled = true;
      return;
    }
    if (reloadedForUpdate) return;
    if (callbacks.shouldDeferReload?.()) {
      // Not safe right now (e.g. mid-playback) -- the new worker is
      // already active and controlling this page regardless (that part
      // isn't optional, see `sw.ts`), only reloading THIS page to run
      // under it is being held back. Surface the prompt instead so the
      // user can finish it at a natural moment via `applyUpdate()`.
      callbacks.onUpdateAvailable?.(registration);
      return;
    }
    reloadOnce();
  });

  // Root-relative and root-scoped on purpose -- see `mobile/sw.ts`'s
  // file comment and the SW build in `vite.config.ts`. `type: "module"`
  // is unconditional because this whole mobile shell is Android+Chrome
  // only (module service workers have been supported there for years);
  // Safari's lack of support is explicitly out of scope (see the plan).
  const registration = await navigator.serviceWorker.register("/sw.js", {
    type: "module",
    scope: "/",
  });

  let persisted = false;
  try {
    persisted = (await navigator.storage?.persist?.()) ?? false;
  } catch (err) {
    console.error("[mobile] navigator.storage.persist() threw", err);
  }

  return { registration, persisted };
}
