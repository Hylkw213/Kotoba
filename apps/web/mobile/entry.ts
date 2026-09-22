/**
 * Shell selection: decides, at runtime, whether this load of the app
 * should be the mobile shell or the ordinary desktop one -- and, only
 * when it picks mobile, makes the PWA manifest discoverable and lets the
 * mounted shell register the service worker. `src/main.tsx`
 * dynamic-imports this module (guarded by `VITE_MOBILE`) and defers to
 * `selectShell`'s verdict; see that file's comment for why this is the
 * one place `src/` is allowed to know `mobile/` exists at all (enforced
 * by `mobile/boundary.test.ts`).
 *
 * Selection order (see the M7 plan's "Reachability" / "folder layout"):
 *   1. running as an installed PWA (`display-mode: standalone`) -> mobile
 *   2. an explicit persisted choice (localStorage) -> honour it
 *   3. otherwise coarse pointer AND narrow viewport -> *offer*, don't force
 *
 * Only cases 1 and 2 ever register the service worker (that happens
 * inside the mounted shell, see `shell/MobileApp.tsx`). Case 3 must
 * NOT -- dragging a desktop browser window narrow also makes a
 * touchscreen laptop's "coarse pointer" query match, and silently
 * installing a SW on a workstation is exactly the failure mode
 * CLAUDE.md / the plan's "Hard constraints" call out. Case 3 instead
 * mounts a dismissible offer banner (`main-mobile.tsx`'s
 * `mountShellOfferBanner`) alongside the still-rendering desktop app;
 * only opting in from there (which persists case 2's choice) ever
 * reaches the SW-registering path.
 */

import { MOBILE_SHELL_STORAGE_KEY, type ShellChoice } from "./offline/protocol";
import { mountMobileShell, mountShellOfferBanner } from "./main-mobile";

export type ShellDecision = "mobile" | "desktop" | "offer";

const MANIFEST_HREF = "/manifest.webmanifest";
const NARROW_VIEWPORT_QUERY = "(max-width: 700px)";

/**
 * Pure: takes its inputs instead of reading `window`/`matchMedia`
 * itself, so the decision table is testable with no browser at all --
 * see `lib/panelResize.ts` / `player/needChunk.ts` for the pure-core +
 * thin-shell pattern this repo uses elsewhere. `selectShell` below is
 * the thin, DOM-touching shell around it.
 */
export function decideShell(input: {
  standalone: boolean;
  persistedChoice: ShellChoice | null;
  coarsePointer: boolean;
  narrowViewport: boolean;
}): ShellDecision {
  if (input.standalone) return "mobile";
  if (input.persistedChoice === "mobile") return "mobile";
  if (input.persistedChoice === "desktop") return "desktop";
  if (input.coarsePointer && input.narrowViewport) return "offer";
  return "desktop";
}

/** Same try/catch-wrapped pattern as `lib/panelResize.ts`'s
 * `loadStoredWidth`: a corrupted or unavailable `localStorage` just
 * means "no persisted choice", not a crash. */
export function readPersistedShellChoice(): ShellChoice | null {
  try {
    const raw = window.localStorage.getItem(MOBILE_SHELL_STORAGE_KEY);
    return raw === "mobile" || raw === "desktop" ? raw : null;
  } catch {
    return null;
  }
}

/** The write side of `readPersistedShellChoice`. Unused by this module
 * itself (nothing here ever calls it) -- kept as the one documented,
 * exported way to persist a shell choice, but both callers that actually
 * exist (`main-mobile.tsx`'s offer-banner "Switch to mobile view", and
 * `MobileApp.tsx`'s "Switch to desktop view" escape hatch) duplicate this
 * exact try/catch write locally instead of importing it -- importing FROM
 * `main-mobile.tsx` back INTO this module (which imports
 * `mountShellOfferBanner`/`mountMobileShell` FROM it) would be circular.
 * Failures are swallowed the same way `lib/panelResize.ts`'s `storeWidth`
 * swallows them: a reload without a persisted write just falls back to
 * case 3's live viewport check instead of remembering the choice. */
export function persistShellChoice(choice: ShellChoice): void {
  try {
    window.localStorage.setItem(MOBILE_SHELL_STORAGE_KEY, choice);
  } catch {
    // ignore -- see comment above
  }
}

/**
 * Makes the PWA manifest discoverable without ever touching
 * `index.html` (the plan's folder layout marks it UNCHANGED -- a
 * `<link rel="manifest">` baked into the shared shell would apply to
 * the desktop session too, which is exactly the "pollute the core
 * product" this milestone exists to avoid). Injecting the `<link>` at
 * runtime, only from the mobile path, is a standard technique for SPAs
 * that want the manifest to apply conditionally: Chrome's install
 * criteria evaluator does pick up a manifest link added to `document`
 * after the initial load. Idempotent -- guards against StrictMode's
 * double effect invoke the same way `offline/register.ts` does.
 */
function ensureManifestLink(): void {
  if (document.head.querySelector('link[rel="manifest"]')) return;
  const link = document.createElement("link");
  link.rel = "manifest";
  link.href = MANIFEST_HREF;
  document.head.appendChild(link);
}

/** The app's own light/dark background colours, kept in sync by hand with
 * `--bg` in `src/styles.css` (`#faf9f6` light, `#1a1815` under
 * `prefers-color-scheme: dark`). */
const THEME_COLOR_LIGHT = "#faf9f6";
const THEME_COLOR_DARK = "#1a1815";

/** Makes Android's system bars follow the app's colour scheme.
 *
 * Without this the phone's navigation bar (back/home/recents) renders
 * WHITE under a dark-mode app -- reported from a real device. A web app
 * manifest can only carry ONE `theme_color`, with no media query, so the
 * scheme-aware half has to be `<meta name="theme-color">`, which Chrome
 * does honour per `prefers-color-scheme`. Injected at runtime from the
 * mobile path only, for the same reason `ensureManifestLink` is: baking
 * it into `index.html` would recolour the desktop session's browser UI
 * too.
 *
 * Idempotent, like everything else on this path (StrictMode). */
function ensureThemeColorMeta(): void {
  if (document.head.querySelector('meta[name="theme-color"]')) return;
  for (const [scheme, color] of [
    ["light", THEME_COLOR_LIGHT],
    ["dark", THEME_COLOR_DARK],
  ] as const) {
    const meta = document.createElement("meta");
    meta.name = "theme-color";
    meta.media = `(prefers-color-scheme: ${scheme})`;
    meta.content = color;
    document.head.appendChild(meta);
  }
}

/**
 * Called once by `src/main.tsx`. Returns `true` if it took over
 * `rootEl` (the mobile shell), `false` if the caller should render the
 * desktop app exactly as it did before M7 -- true only for the "mobile"
 * decision; both "desktop" and "offer" fall through to the desktop app.
 *
 * "offer" additionally mounts a dismissible banner (see
 * `main-mobile.tsx`'s `mountShellOfferBanner`) ALONGSIDE the desktop app
 * that's about to render -- without this, a fresh phone visit never gets
 * a manifest link at all (only the "mobile" branch below calls
 * `ensureManifestLink`), so there would be nothing for Chrome's "Add to
 * Home Screen" install criteria to evaluate and no way to reach the
 * mobile shell short of already knowing to clear site data / use a
 * different browser. The banner's own "switch to mobile" action persists
 * case 2's choice and reloads, which is what makes the manifest -- and
 * therefore installability -- appear on the next load.
 */
export function selectShell(rootEl: HTMLElement): boolean {
  const decision = decideShell({
    standalone: window.matchMedia("(display-mode: standalone)").matches,
    persistedChoice: readPersistedShellChoice(),
    coarsePointer: window.matchMedia("(pointer: coarse)").matches,
    narrowViewport: window.matchMedia(NARROW_VIEWPORT_QUERY).matches,
  });

  if (decision === "offer") {
    mountShellOfferBanner();
    return false;
  }

  if (decision !== "mobile") return false;

  ensureManifestLink();
  ensureThemeColorMeta();
  mountMobileShell(rootEl);
  return true;
}
