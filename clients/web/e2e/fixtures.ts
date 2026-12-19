import { test as base } from "@playwright/test";
import { readFileSync } from "node:fs";

export { expect } from "@playwright/test";

/** Signed in as the device registry.sh added. `shot` saves e2e/screenshots/<spec>/<name>.png. */
export const test = base.extend<{ shot: (name: string) => Promise<void> }>({
  page: async ({ page }, use) => {
    const token = readFileSync(new URL(".state/token", import.meta.url), "utf8").trim();
    await page.addInitScript((t) => localStorage.setItem("bright.token", t), token);
    await use(page);
  },
  shot: async ({ page }, use, info) => {
    const spec = info.titlePath[0].replace(/\.spec\.ts$/, "");
    await use(async (name) => {
      const path = new URL(`screenshots/${spec}/${name}.png`, import.meta.url).pathname;
      await page.screenshot({ path, animations: "disabled" });
    });
  },
});
