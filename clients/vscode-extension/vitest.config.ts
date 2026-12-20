import { resolve } from "node:path";
import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

const extRoot = resolve(__dirname);
const webSrc = resolve(extRoot, "../../web/src");

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@web": webSrc,
    },
    dedupe: ["react", "react-dom", "lucide-react"],
  },
  test: {
    globals: true,
    include: ["tests/**/*.test.ts", "tests/**/*.test.tsx"],
    environmentMatchGlobs: [
      ["tests/**/*.test.tsx", "jsdom"],
      ["tests/**/*.test.ts", "node"],
    ],
    setupFiles: ["./tests/setup.ts"],
  },
});
