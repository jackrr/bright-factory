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
