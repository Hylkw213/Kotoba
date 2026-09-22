import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";

const rootEl = document.getElementById("root");
if (!rootEl) throw new Error("missing #root element");

function renderDesktopApp(): void {
  createRoot(rootEl!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

// The one place `src/` is allowed to know `mobile/` exists at all --
// enforced by `mobile/boundary.test.ts`. Guarded on `VITE_MOBILE` (set
// only by `VITE_MOBILE=1 npm run build`) so a plain desktop build never
// even reaches this branch; with the flag off, `renderDesktopApp()`
// below runs exactly as it always did.
//
// `mobile/entry.ts` owns the actual shell-selection logic (installed
// PWA? persisted choice? coarse+narrow "offer"?) and, only when it
// decides the mobile shell should own the page, mounts it itself and
// returns `true`. Anything else -- including "offer, don't force" --
// returns `false` and we render the desktop app below, unchanged.
if (import.meta.env.VITE_MOBILE) {
  void import("../mobile/entry.ts").then((mod) => {
    if (!mod.selectShell(rootEl)) renderDesktopApp();
  });
} else {
  renderDesktopApp();
}
