import { expect, test } from "./fixtures.ts";
import type { Page } from "@playwright/test";

async function start(page: Page, text: string) {
  await page.goto("/");
  await page.getByPlaceholder("Start a conversation").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page).toHaveURL(/\/sessions\//);
}

async function send(page: Page, text: string) {
  await page.getByPlaceholder("Message echo").fill(text);
  await page.getByRole("button", { name: "Send", exact: true }).click();
}

test("a reply", async ({ page, shot }) => {
  await start(page, "hello");
  await expect(page.getByText("[] hello")).toBeVisible();
  await shot("reply");
  await page.getByRole("button", { name: "Sessions" }).click();
  await expect(page.getByRole("heading", { name: "Inbox" })).toBeVisible();
  await expect(page.getByRole("link", { name: /^hello/ })).toHaveAttribute("aria-current", "page");
  await shot("sidebar");
  await page.setViewportSize({ width: 1440, height: 900 });
  await shot("desktop");
  await page.locator(".row.current").getByRole("button", { name: "Archive" }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByRole("link", { name: /^hello/ })).toHaveCount(0);
});

test("tool calls", async ({ page, shot }) => {
  await start(page, "run ls /etc");
  await expect(page.getByText("[] run ls /etc")).toBeVisible();
  await shot("collapsed");
  await page.getByText("1 tool call").click();
  await shot("expanded");
});

test("a message sent mid-turn", async ({ page, shot }) => {
  await start(page, "wait");
  await expect(page.getByRole("button", { name: "Halt" })).toBeVisible();
  await shot("working");
  await send(page, "follow up");
  await expect(page.getByRole("button", { name: "Send now" })).toBeVisible();
  await shot("queued");
  await page.getByRole("button", { name: "Send now" }).click();
  await expect(page.getByText(/follow up$/)).toHaveCount(2);
  await shot("sent");
});

const MARKDOWN = [
  "Summary",
  "",
  "## Findings",
  "",
  "- **bold** item with `inline code`",
  "- a [link](https://example.com)",
  "",
  "```",
  "const x = 1;",
  "```",
  "",
  "| a | b |",
  "| - | - |",
  "| 1 | 2 |",
].join("\n");

test("markdown in a reply", async ({ page, shot }) => {
  await start(page, MARKDOWN);
  const reply = page.locator(".msg-agent .md");
  await expect(reply.getByRole("heading", { name: "Findings" })).toBeVisible();
  await expect(reply.locator("strong")).toHaveText("bold");
  await expect(reply.locator("pre code")).toHaveText("const x = 1;\n");
  await expect(reply.getByRole("link", { name: "link" })).toHaveAttribute("target", "_blank");
  await expect(page.locator(".msg-me .md")).toHaveCount(0);
  await shot("phone");
  await page.setViewportSize({ width: 1440, height: 900 });
  await shot("desktop");
});
