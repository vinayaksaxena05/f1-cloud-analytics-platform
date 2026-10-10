/// <reference types="vitest" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The browser only ever talks to its own origin; /api is proxied to the local
// APEX API on 127.0.0.1. No AWS credentials or endpoints reach the frontend.
const apiPort = Number(process.env.APEX_API_PORT ?? 8077);
const webPort = Number(process.env.APEX_WEB_PORT ?? 5177);
const proxy = { "/api": { target: `http://127.0.0.1:${apiPort}`, changeOrigin: false } };

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: webPort, strictPort: true, proxy },
  preview: { host: "127.0.0.1", port: webPort, strictPort: true, proxy },
  build: { outDir: "dist", sourcemap: false, chunkSizeWarningLimit: 900 },
  test: { environment: "jsdom", globals: true, setupFiles: ["./src/test/setup.ts"], css: false },
});
