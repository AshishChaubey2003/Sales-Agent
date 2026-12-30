import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/** Builds the single-file embeddable script: dist-widget/widget.js */
export default defineConfig({
  plugins: [react()],
  define: { "process.env.NODE_ENV": JSON.stringify("production") },
  build: {
    outDir: "dist-widget",
    emptyOutDir: true,
    sourcemap: false,
    cssCodeSplit: false,
    minify: true,
    lib: { entry: "src/widget/entry.ts", name: "SalesAgentWidgetBundle", formats: ["iife"], fileName: () => "widget.js" },
  },
});
