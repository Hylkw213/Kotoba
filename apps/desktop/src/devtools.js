// Whether DevTools may be opened. Allowed in dev (unpackaged or
// KOTOBA_DEV=1) or when KOTOBA_DEVTOOLS=1 is set explicitly -- so a release
// build can still be inspected on purpose.
//
// Applied as `webPreferences.devTools`; with it false the default menu's
// Ctrl+Shift+I / F12 do nothing, while the rest of the default menu
// (Ctrl+R reload, copy/paste/undo, ...) is left untouched. That is simpler
// and less risky than hand-building a replacement menu.
"use strict";

function devToolsAllowed({ dev, env }) {
  return Boolean(dev) || (env && env.KOTOBA_DEVTOOLS) === "1";
}

module.exports = { devToolsAllowed };
