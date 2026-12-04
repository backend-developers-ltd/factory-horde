import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig(({ command }) => ({
  plugins: [react()],
  // Django's collectstatic publishes the build under /static/; the dev server serves the app's own routes at /.
  base: command === "build" ? "/static/" : "/",
  build: {
    // The production CSP allows fonts and images only from 'self', so no asset may become a data: URI.
    assetsInlineLimit: 0,
  },
  server: {
    proxy: {
      // Keep the browser's Host header so Django's CSRF origin check accepts the dev server origin.
      "/api": { target: "http://localhost:8000", changeOrigin: false },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    env: { TZ: "UTC" },
    pool: "threads",
    maxWorkers: 2,
    restoreMocks: true,
    unstubGlobals: true,
  },
}));
