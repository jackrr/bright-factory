import { expect, test } from "./fixtures.ts";

// The registry's harness list is mocked so the specs can offer harnesses the e2e
// registry does not configure, like the assistant harness the GUI defaults to.

test("defaults to the assistant harness", async ({ page, shot }) => {
  await page.route("**/api/v1/harnesses", (r) => r.fulfill({ json: { harnesses: ["echo", "assistant"], default: "echo" } }));
  await page.goto("/");
  const harness = page.getByLabel("Harness");
  await expect(harness).toHaveValue("assistant");
  await expect(harness.locator("option")).toHaveText(["echo", "assistant"]);
  await shot("assistant-default");
  await page.setViewportSize({ width: 1440, height: 900 });
  await shot("assistant-default-desktop");
});

test("falls back to the registry's default without assistant", async ({ page }) => {
  await page.route("**/api/v1/harnesses", (r) => r.fulfill({ json: { harnesses: ["echo", "other"], default: "other" } }));
  await page.goto("/");
  await expect(page.getByLabel("Harness")).toHaveValue("other");
});