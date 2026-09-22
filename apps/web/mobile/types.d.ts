/// <reference types="vite/client" />
// ^ Same reference `src/vite-env.d.ts` carries for the desktop program --
// added here (M7.5) because `mobile/tsconfig.json`'s `include` is scoped
// to `mobile/` and so never picked up `src/vite-env.d.ts` on its own.
// That was invisible until this unit made `mobile/` actually import
// substantial parts of `src/` (composing `TextView`/`PlayerBar`/
// `Reader.tsx`'s exported helpers, per the plan's "must respect" #3),
// which transitively pulls in `ExportDialog.tsx`/`KOReaderSync.tsx`'s
// plain CSS side-effect imports (`import "../exports.css"` etc.) --
// without `vite/client`'s ambient `declare module "*.css"`, `npx tsc -p
// mobile/tsconfig.json --noEmit` fails on those with "cannot find module"
// even though the files themselves are untouched and correct. This is
// additive only (an ambient .d.ts, picked up because mobile/tsconfig's
// `include: ["**/*.ts", ...]` matches `*.d.ts` too) -- no other file
// changes.

/** Inlined by the SW's own Vite build via `define` (see
 * `vite.config.ts`, `mode === "sw"`) -- a build id baked directly into
 * `sw.ts`'s own bytes so every deploy changes the registered script,
 * which is what drives the browser's update-detection (see that file's
 * `fetch` handler comment). Also baked into the precache's cache name
 * (`shell-v${BUILD_ID}`) so `activate` can always tell "this build's
 * shell cache" apart from a stale one. */
declare const __BUILD_ID__: string;
