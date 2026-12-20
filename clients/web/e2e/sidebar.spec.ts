import type { Conversation, Inbox, Session } from "@bright-factory/protocol";
import { expect, test } from "./fixtures.ts";

const session = (id: string, over: Partial<Session> = {}): Session => ({
  id,
  harness: "claude-code",
  origin: "me",
  parent_id: null,
  status: "idle",
  created_at: new Date(Date.now() - 3_600_000).toISOString(),
  ...over,
});

const convo = (id: string, seq: number, over: Partial<Conversation> = {}): Conversation => ({
  session: session(id),
  tree: [],
  attention: "done",
  last_seq: seq,
  read_seq: 0,
  unread: false,
  archived: false,
  loop: null,
  loop_key: null,
  ...over,
});

const inbox: Inbox = {
  conversations: [
    convo("r1", 9, {
      loop: "code-review",
      loop_key: "acme/widgets#12",
      attention: "needs-me",
      session: session("r1", { origin: "loop", status: "needs-me" }),
    }),
    convo("r2", 4, { loop: "code-review", loop_key: "acme/widgets#11" }),
    convo("t1", 8, { loop: "triage", loop_key: "JAC-1" }),
    convo("m1", 2, { unread: true }),
    convo("m2", 6, {
      tree: [session("c1", { parent_id: "m2", status: "needs-me" }), session("c2", { parent_id: "c1" })],
      attention: "needs-me",
    }),
  ],
};

test("sections", async ({ page, shot }) => {
  await page.route("**/api/v1/inbox", (r) => r.fulfill({ json: inbox }));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  const sidebar = page.locator(".sidebar");
  await expect(sidebar.getByRole("button", { name: /code-review/ })).toHaveAttribute("aria-expanded", "true");
  await expect(sidebar.getByRole("button", { name: /triage/ })).toHaveAttribute("aria-expanded", "false");
  await expect(sidebar.getByRole("link", { name: /acme\/widgets#12/ })).toBeVisible();
  await expect(sidebar.getByRole("link", { name: /JAC-1/ })).toHaveCount(0);
  await expect(sidebar.getByRole("button", { name: "2 sub-sessions" })).toHaveAttribute("aria-expanded", "true");
  const rows = await sidebar.locator(".row-main").evaluateAll((as) => as.map((a) => a.getAttribute("href")));
  expect(rows).toEqual(["/sessions/m2", "/sessions/c1", "/sessions/c2", "/sessions/m1", "/sessions/r1", "/sessions/r2"]);
  await shot("desktop");
  await sidebar.getByRole("button", { name: /triage/ }).click();
  await expect(sidebar.getByRole("link", { name: /JAC-1/ })).toBeVisible();
});
