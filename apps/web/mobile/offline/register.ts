/**
 * Service-worker registration. The ONLY thing that installs `dist/sw.js`
 * (see `vite.config.ts` / `mobile/sw.ts`) is a call to
 * `registerServiceWorker()`, and the only caller is the mounted mobile
 * shell (currently `shell/placeholder.tsx`; M7.5 replaces it) when
 * `mobile/entry.ts`'s `selectShell` decides cases 1/2 apply. The desktop
 * app never calls this at all, so it never has a service worker, full
 * stop -- that's what confines the deploy-staleness cost (see the M7
 * plan's "Where it will leak") to the phone.
 *
 * Idempotency: `main.tsx` renders its React tree under `<StrictMode>`,
 * which in dev double-invokes effects -- so whatever calls this (a mount
 * effect, eventually) may call it twice in quick succession.
 * `navigator.serviceWorker.register()` itself is idempotent (repeat
 * calls with the same script URL just resolve to the existing
 * registration), but OUR listener setup below is not idempotent by
 * default -- attaching `updatefound`/`controllerchange` listeners twice
 * would fire `onUpdateAvailable` (and the reload logic) twice.
 * `registerPromise` is the guard: the real work in `doRegister` runs
 * exactly once no matter how many times `registerServiceWorker` is
 * called, and every caller gets the same promise/result.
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
  /** Fired when a new worker is sitting in `registration.waiting` --
   * either it just finished installing behind the currently active one,
   * or it was already waiting when this page loaded. Render this as a
   * "new version -- reload" prompt; do NOT call `applyUpdate`
   * automatically from here (see that function's comment for why). */
  onUpdateAvailable?: (registration: ServiceWorkerRegistration) => void;
}

let registerPromise: Promise<RegisterResult> | null = null;

// Guards the controllerchange -> reload wired up inside `doRegister`
// (triggered by `applyUpdate`, below). `controllerchange` also fires the
// very FIRST time a page becomes controlled at all -- going from no
// controller to one, via `clients.claim()` on first install (see
// `sw.ts`'s conditional `skipWaiting()`) -- and that transition must NOT
// reload the page (there is nothing to "update" to; it's the same page
// that just registered). Only `applyUpdate`, called in direct response
// to the user accepting an update prompt, sets `updateApproved` first.
let updateApproved = false;
let reloadedForUpdate = false;

export function registerServiceWorker(callbacks: RegisterCallbacks = {}): Promise<RegisterResult> {
  if (!registerPromise) registerPromise = doRegister(callbacks);
  return registerPromise;
}

/**
 * Tells a worker parked in `registration.waiting` to take over. Only
 * call this in direct response to the user accepting an "update
 * available" prompt (see `RegisterCallbacks.onUpdateAvailable`) --
 * calling it unconditionally on every update would yank a reload out
 * from under someone mid-chapter, which is exactly what the plan's
 * "non-negotiable SW behaviors" forbids. Once the waiting worker
 * activates, `navigator.serviceWorker`'s `controllerchange` event
 * reloads the page (listener installed once, inside `doRegister`) so the
 * new code actually takes effect.
 */
export function applyUpdate(registration: ServiceWorkerRegistration): void {
  const waiting = registration.waiting;
  if (!waiting) return;
  updateApproved = true;
  const message: ClientToSwMessage = { type: "skipWaiting" };
  waiting.postMessage(message);
}

async function doRegister(callbacks: RegisterCallbacks): Promise<RegisterResult> {
  if (!("serviceWorker" in navigator)) {
    throw new Error("navigator.serviceWorker is unavailable (not a supported browser/secure context)");
  }

  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (!updateApproved || reloadedForUpdate) return;
    reloadedForUpdate = true;
    window.location.reload();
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

  function checkForWaitingWorker(): void {
    if (registration.waiting) callbacks.onUpdateAvailable?.(registration);
  }
  // Covers the page loading fresh into an update that finished
  // installing in the background during an earlier/closed session.
  checkForWaitingWorker();

  registration.addEventListener("updatefound", () => {
    const installing = registration.installing;
    if (!installing) return;
    installing.addEventListener("statechange", () => {
      // "installed" while there's ALREADY a controller means a genuine
      // update is now parked behind the page(s) still running the old
      // worker -- as opposed to the very first install, which has no
      // controller yet and (per `sw.ts`'s `install` handler) calls
      // `skipWaiting()` itself, so it never lingers in "installed" at
      // all and this branch is simply never taken for it.
      if (installing.state === "installed" && navigator.serviceWorker.controller) {
        checkForWaitingWorker();
      }
    });
  });

  let persisted = false;
  try {
    persisted = (await navigator.storage?.persist?.()) ?? false;
  } catch (err) {
    console.error("[mobile] navigator.storage.persist() threw", err);
  }

  return { registration, persisted };
}
