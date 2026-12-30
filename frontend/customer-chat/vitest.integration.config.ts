import { defineConfig } from "vitest/config";

// Opt-in: talks to a REAL running backend (see README). Skipped when not configured.
export default defineConfig({
  test: {
    environment: "node",
    include: ["src/**/*.integration.test.ts"],
    testTimeout: 60_000,
  },
});
