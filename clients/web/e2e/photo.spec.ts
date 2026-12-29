import { expect, test } from "./fixtures.ts";

// A 1x1 PNG, the smallest real image there is.
const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64",
);

const FILE = { name: "cat.png", mimeType: "image/png", buffer: PNG };

test("attach a photo to a new chat", async ({ page, shot }) => {
  await page.goto("/");
  await page.getByPlaceholder("Start a conversation").fill("look at this");
  await page.getByLabel("Attach photo").setInputFiles(FILE);
  await expect(page.locator(".attach-preview img")).toBeVisible();
  await shot("attached");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page).toHaveURL(/\/sessions\//);
  const photo = page.locator(".msg-me figure.photo img");
  await expect(photo).toBeVisible();
  await expect(photo).toHaveAttribute("alt", "cat.png");
  // The echo agent's reply names the file part.
  await expect(page.getByText(/File cat\.png/)).toBeVisible();
  await shot("photo-phone");
  await page.setViewportSize({ width: 1440, height: 900 });
  await shot("photo-desktop");
});

test("attach a photo on its own", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Attach photo").setInputFiles(FILE);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page).toHaveURL(/\/sessions\//);
  await expect(page.locator(".msg-me figure.photo img")).toBeVisible();
});

test("attach a photo mid-conversation", async ({ page, shot }) => {
  await page.goto("/");
  await page.getByPlaceholder("Start a conversation").fill("hello");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("[] hello")).toBeVisible();
  await page.getByPlaceholder("Message echo").fill("and this");
  await page.getByLabel("Attach photo").setInputFiles(FILE);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.locator(".msg-me figure.photo img")).toHaveCount(1);
  await shot("mid-conversation");
});

test("remove a photo before sending", async ({ page }) => {
  await page.goto("/");
  await page.getByPlaceholder("Start a conversation").fill("hi");
  await page.getByLabel("Attach photo").setInputFiles(FILE);
  await page.getByRole("button", { name: "Remove photo" }).click();
  await expect(page.locator(".attach-preview")).toHaveCount(0);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page).toHaveURL(/\/sessions\//);
  await expect(page.locator("figure.photo")).toHaveCount(0);
});