/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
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
