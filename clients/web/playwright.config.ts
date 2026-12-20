import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig, devices } from "@playwright/test";

const registryPort = 8199;
const webPort = 5199;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  use: {
    ...devices["Pixel 7"],
    channel: "chromium",
    // Chromium crashes at launch when $XDG_CONFIG_HOME isn't writable, as in agent sandboxes.
    launchOptions: { env: { ...process.env, XDG_CONFIG_HOME: join(tmpdir(), "bright-e2e-config") } },
    baseURL: `http://127.0.0.1:${webPort}`,
  },
  webServer: [
    {
      command: "./e2e/registry.sh",
      env: { BRIGHT_REGISTRY_PORT: String(registryPort) },
      url: `http://127.0.0.1:${registryPort}/healthz`,
      timeout: 60_000,
    },
    {
      command: `vite --host 127.0.0.1 --port ${webPort} --strictPort`,
      env: { BRIGHT_REGISTRY_URL: `http://127.0.0.1:${registryPort}` },
      url: `http://127.0.0.1:${webPort}`,
    },
  ],
});
