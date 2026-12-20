import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const extRoot = resolve(__dirname);
const webSrc = resolve(extRoot, "../../web/src");

export default defineConfig({
  root: resolve(extRoot, "webview"),
  base: "./",
  plugins: [react()],
  resolve: {
    alias: {
      "@web": webSrc,
    },
    dedupe: ["react", "react-dom", "lucide-react"],
  },
  build: {
    outDir: resolve(extRoot, "dist/webview"),
    emptyOutDir: true,
    sourcemap: false,
    target: "es2022",
    rollupOptions: {
      output: {
        entryFileNames: "assets/index.js",
        chunkFileNames: "assets/[name].js",
        assetFileNames: "assets/[name][extname]",
      },
    },
  },
});
