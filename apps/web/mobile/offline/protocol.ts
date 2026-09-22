/**
 * Wire types shared between the app and the service worker, plus the
 * localStorage key that records an explicit mobile/desktop shell choice
 * (see `mobile/entry.ts`'s selection order, case 2).
 *
 * Deliberately tiny for M7.1: only what registration itself needs
 * (telling a waiting worker to activate). M7.2 (routing), M7.3 (the
 * position outbox) and M7.4 (downloads) will each grow
 * `ClientToSwMessage` / add a `SwToClientMessage` union as the SW starts
 * doing more than precache-and-fall-through -- add variants to these
 * unions rather than inventing a second, parallel channel.
 *
 * No DOM types anywhere in this file, on purpose: it's imported by
 * `mobile/sw.ts`, which compiles under `mobile/tsconfig.sw.json`'s
 * `WebWorker` lib, not the app's `DOM` lib (see that tsconfig's
 * comment) -- everything here has to type-check under both.
 */

/** Persisted under `MOBILE_SHELL_STORAGE_KEY`. Both values are explicit
 * opt-in/opt-out; "no choice made yet" is `null` (the key absent), not
 * a third member of this type -- see `mobile/entry.ts`'s `decideShell`. */
export type ShellChoice = "mobile" | "desktop";

export const MOBILE_SHELL_STORAGE_KEY = "kotoba.mobile.shell";

/** Sent from the app to the SW via `ServiceWorker.postMessage`. */
export type ClientToSwMessage =
  /** "A worker is sitting in `registration.waiting` and the user
   * accepted the reload prompt -- activate now." See
   * `offline/register.ts`'s `applyUpdate` and `mobile/sw.ts`'s
   * `message` handler. */
  { type: "skipWaiting" };
