/// <reference types="vitest/config" />
import { readdirSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

/** PDF.js's data files, served from `/pdfjs/` (`src/lib/pdf.ts`): character
 * maps and fonts for PDFs that don't embed theirs, decoders for JPEG 2000 and
 * JBIG2 scans, color profiles. The QuickJS files only run scripts in PDF
 * forms, which Kotoba doesn't do. */
function pdfjsAssets(): Plugin {
  const root = dirname(createRequire(import.meta.url).resolve("pdfjs-dist/package.json"));
  const files = ["LICENSE", ...["cmaps", "standard_fonts", "wasm", "iccs"].flatMap((dir) =>
    readdirSync(join(root, dir))
      .filter((name) => !/quickjs/i.test(name))
      .map((name) => `${dir}/${name}`),
  )];
  return {
    name: "pdfjs-assets",
    configureServer(server) {
      server.middlewares.use("/pdfjs", (req, res, next) => {
        const file = (req.url ?? "").split("?")[0].slice(1);
        if (!files.includes(file)) return next();
        const type = file.endsWith(".wasm") ? "application/wasm" : file.endsWith(".js") ? "text/javascript" : "application/octet-stream";
        res.setHeader("Content-Type", type);
        res.end(readFileSync(join(root, file)));
      });
    },
    generateBundle() {
      for (const file of files) {
        this.emitFile({ type: "asset", fileName: `pdfjs/${file}`, source: readFileSync(join(root, file)) });
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), pdfjsAssets()],
  server: {
    // Fixed host/port so the desktop app's dev mode (`just dev-app`) can find
    // it. Its page origin is kotoba://app, so the HMR websocket needs an
    // explicit address instead of "same host as the page".
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    hmr: { host: "127.0.0.1", port: 5173, protocol: "ws" },
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    // One jsdom per worker thread instead of one per test file (each file
    // still gets its own VM context): setting up jsdom 96 times was ~70% of
    // the run.
    pool: "vmThreads",
    globals: true,
  },
});
