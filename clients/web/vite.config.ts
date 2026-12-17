import { svelte } from "@sveltejs/vite-plugin-svelte";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [svelte()],
  resolve: {
    alias: {
      "@bright-factory/protocol": fileURLToPath(
        new URL("../../protocol/typescript/src/index.ts", import.meta.url),
      ),
    },
  },
  server: {
    proxy: {
      "/api": process.env.BRIGHT_REGISTRY_URL ?? "http://127.0.0.1:8100",
    },
  },
});
