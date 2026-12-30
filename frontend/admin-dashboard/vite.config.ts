/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// Dev only: the API has no CORS for admin routes, so the browser talks to the
// dev server (same origin) and Vite forwards /api/* to the backend with the
// /api prefix removed. In production a reverse proxy must do the same.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = env.DEV_API_PROXY_TARGET ?? "http://127.0.0.1:8000";
  return {
    plugins: [react()],
    // 5173 is the redirect URI already registered for the sales-agent-admin Keycloak client.
    server: {
      port: 5173,
      strictPort: true,
      proxy: { "/api": { target, changeOrigin: true, rewrite: (p) => p.replace(/^\/api/, "") } },
    },
    build: { sourcemap: false },
    test: {
      environment: "jsdom",
      globals: true,
      css: false,
      setupFiles: ["./src/test/setup.ts"],
      include: ["src/**/*.test.{ts,tsx}"],
    },
  };
});
