/// <reference types="vitest/config" />
import { copyFileSync, mkdirSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

/**
 * Copies `mobile/manifest.webmanifest` + `mobile/icons/*` to the dist
 * root (as `manifest.webmanifest` / `icons/*`) once the SW build
 * finishes writing its own output. Plain `node:fs`, not
 * `vite-plugin-static-copy` or similar -- these are two small, static
 * files that don't need a dependency to move. Unlike `sw.js`, neither
 * the manifest nor its icons need to sit at any PARTICULAR path for
 * correctness: the manifest's own `scope`/`start_url` fields (both
 * `"/"`) are what fix its effective scope, not where the file itself is
 * served from (contrast `mobile/sw.ts`'s file comment, where the SW's
 * own URL *is* load-bearing).
 */
function copyMobilePwaAssets(mobileDir: string, distDir: string): Plugin {
  return {
    name: "kotoba-copy-mobile-pwa-assets",
    apply: "build",
    closeBundle() {
      copyFileSync(join(mobileDir, "manifest.webmanifest"), join(distDir, "manifest.webmanifest"));
      const iconsDest = join(distDir, "icons");
      mkdirSync(iconsDest, { recursive: true });
      for (const name of readdirSync(join(mobileDir, "icons"))) {
        copyFileSync(join(mobileDir, "icons", name), join(iconsDest, name));
      }
    },
  };
}

// Two builds share this one file (see package.json's `build` script):
// the normal app (`vite build`) and the service worker (`vite build
// --mode sw`). They can't be the same build -- the SW is a single,
// fixed-name, unhashed entry point emitted at the dist ROOT (`dist/sw.js`)
// so its registration scope is `/`, not the hashed-and-versioned
// `/assets/*` world the app bundle lives in (see `mobile/sw.ts`'s file
// comment, and CLAUDE.md's "Build mechanics", for why root scope
// matters). `mode === "sw"` switches to that second, narrow config;
// everything else (dev server, the app bundle, vitest) is exactly what
// it was before M7.
export default defineConfig(({ mode }) => {
  const mobileDir = fileURLToPath(new URL("./mobile", import.meta.url));
  const distDir = fileURLToPath(new URL("./dist", import.meta.url));

  if (mode === "sw") {
    return {
      plugins: [copyMobilePwaAssets(mobileDir, distDir)],
      build: {
        // The app build (the first `vite build` in package.json's
        // `build` script) already wrote `dist/` by the time this runs --
        // without this, Vite's default "clean the out dir first"
        // behavior would delete it. This is THE load-bearing setting in
        // this whole branch; see CLAUDE.md / the M7 plan's "Things that
        // will get your work rejected".
        emptyOutDir: false,
        outDir: "dist",
        lib: {
          entry: join(mobileDir, "sw.ts"),
          formats: ["es"],
          // Fixed and unhashed, at the dist ROOT -- load-bearing, not a
          // preference (see the comment above `defineConfig`).
          fileName: () => "sw.js",
        },
      },
      define: {
        // Baked directly into the SW's own emitted bytes (see
        // `mobile/sw.ts`), so every deploy changes `sw.js` itself and
        // the browser's normal periodic re-check of a registered SW
        // script actually finds something different -- that's what
        // drives the whole install/activate/"update available" chain.
        __BUILD_ID__: JSON.stringify(Date.now().toString(36)),
      },
    };
  }

  return {
    plugins: [react()],
    server: {
      proxy: {
        "/api": {
          target: "http://localhost:8000",
          changeOrigin: true,
        },
      },
    },
    test: {
      environment: "jsdom",
      globals: true,
    },
  };
});
