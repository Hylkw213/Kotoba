/**
 * The mobile React root -- `mobile/entry.ts`'s counterpart to `src/
 * main.tsx`'s `renderDesktopApp`. Two things get mounted from here, both
 * outside `#root`'s normal desktop tree so neither one requires touching
 * `src/`:
 *
 *  - `mountMobileShell(rootEl)` -- takes over `#root` itself once
 *    `entry.ts`'s `selectShell` has decided the mobile shell owns the
 *    page (cases 1/2 of its selection order). Replaces M7.1's
 *    `shell/placeholder.tsx`.
 *  - `mountShellOfferBanner()` -- the case-3 "offer, don't force" UI.
 *    The desktop app is still rendering into `#root` at this point (see
 *    `entry.ts`), so this mounts into its OWN host element appended to
 *    `document.body` instead of touching `#root`.
 *
 * `shell/mobile.css` is imported here (a plain side-effect import, same
 * as `src/main.tsx`'s own `import "./styles.css"`) rather than from
 * `entry.ts`, so `entry.ts` stays a plain non-JSX `.ts` module -- it only
 * ever calls into this file, never renders anything itself.
 */

import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";
import { MOBILE_SHELL_STORAGE_KEY, type ShellChoice } from "./offline/protocol";
import { MobileApp } from "./shell/MobileApp";
import "./shell/mobile.css";

/** Same try/catch-swallow pattern `entry.ts`'s `persistShellChoice` and
 * `shell/placeholder.tsx`'s old `persistDesktopChoice` both used --
 * duplicated (not imported from `entry.ts`) specifically to avoid a
 * circular import, since `entry.ts` imports `mountMobileShell`/
 * `mountShellOfferBanner` FROM this file. See `entry.ts`'s file comment
 * for the read side of the same key. */
function persistShellChoice(choice: ShellChoice): void {
  try {
    window.localStorage.setItem(MOBILE_SHELL_STORAGE_KEY, choice);
  } catch {
    // ignore -- a failed write just means the next load falls back to
    // entry.ts's live viewport check instead of remembering the choice.
  }
}

const OFFER_BANNER_HOST_ID = "kotoba-mobile-shell-offer";

/**
 * Case-3 UI: "this looks like a phone -- want the mobile reader?" A
 * dismissible affordance, NOT a redirect -- the desktop app keeps
 * rendering underneath. Opting in persists the choice (case 2 picks it
 * up on the next load, which is also when the PWA manifest first becomes
 * discoverable -- see `entry.ts`'s `ensureManifestLink`) and reloads so
 * `selectShell` re-decides with that persisted choice in hand. Dismissing
 * just hides the banner for this page load; it deliberately does NOT
 * persist "desktop" (that would be a much stronger, and unasked-for,
 * statement than "not right now" -- the explicit case-2 desktop choice
 * stays reserved for the mobile shell's own "Switch to desktop view"
 * escape hatch).
 */
function OfferBanner() {
  const [dismissed, setDismissed] = useState(false);
  if (dismissed) return null;

  function switchToMobile(): void {
    persistShellChoice("mobile");
    window.location.reload();
  }

  return (
    <div className="mobile-shell-offer" role="dialog" aria-label="Switch to the mobile reader">
      <p className="mobile-shell-offer-text">
        This looks like a phone. Kotoba has a mobile reader with an installable, offline-capable app.
      </p>
      <div className="mobile-shell-offer-actions">
        <button type="button" className="mobile-shell-offer-switch" onClick={switchToMobile}>
          Switch to mobile view
        </button>
        <button
          type="button"
          className="mobile-shell-offer-dismiss"
          aria-label="Not now"
          onClick={() => setDismissed(true)}
        >
          Not now
        </button>
      </div>
    </div>
  );
}

/** Called once by `entry.ts`'s `selectShell` for the "offer" decision.
 * Idempotent (guards against being called twice, e.g. a future StrictMode
 * effect calling `selectShell` again) by checking for its own host element
 * first -- same reasoning as `entry.ts`'s `ensureManifestLink`. */
export function mountShellOfferBanner(): void {
  if (document.getElementById(OFFER_BANNER_HOST_ID)) return;
  const host = document.createElement("div");
  host.id = OFFER_BANNER_HOST_ID;
  document.body.appendChild(host);
  createRoot(host).render(
    <StrictMode>
      <OfferBanner />
    </StrictMode>,
  );
}

/** Called once by `entry.ts`'s `selectShell` for the "mobile" decision.
 * `<StrictMode>` matches `src/main.tsx`'s own wrapping of `<App />` --
 * double-invoked effects in dev are exactly what exercises
 * `registerServiceWorker`'s idempotency guard (see `MobileApp.tsx`). */
export function mountMobileShell(rootEl: HTMLElement): void {
  createRoot(rootEl).render(
    <StrictMode>
      <MobileApp />
    </StrictMode>,
  );
}
