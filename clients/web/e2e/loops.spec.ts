import type { Loops } from "@bright-factory/protocol";
import { expect, test } from "./fixtures.ts";

const session = (id: string, status: string) => ({
  id,
  harness: "claude-code",
  origin: "loop",
  parent_id: null,
  status,
  created_at: new Date(Date.now() - 3_600_000).toISOString(),
  trace_id: "t",
});

const loops = {
  loops: [
    {
      name: "code-review",
      source: "github",
      prompt: "You are the code review bot for a GitHub App.\n\nReview the pull request.",
      harness: null,
      model: null,
      enabled: true,
      seeded: true,
      triggers: [
        {
          event: "pull_request.opened",
          match: { draft: "^false$", association: "^(OWNER|MEMBER|COLLABORATOR)$" },
          dedup: "{repo}#{number}",
          concurrency: "{repo}#{number}",
        },
        { event: "issue_comment.created", match: { body: "^\\s*/review\\b" }, dedup: "{id}" },
      ],
      runs: [
        { key: "acme/widgets:comment:901", session: session("s2", "working") },
        { key: "acme/widgets#12", session: session("s1", "done") },
      ],
    },
  ],
} as unknown as Loops;

test("loops", async ({ page, shot }) => {
  await page.route("**/api/v1/loops", (r) => r.fulfill({ json: loops }));
  await page.goto("/");
  await page.getByRole("button", { name: "Sessions" }).click();
  await page.getByRole("link", { name: "Loops" }).click();
  await expect(page.getByRole("heading", { name: "code-review" })).toBeVisible();
  await expect(page.getByText("acme/widgets#12")).toBeVisible();
  await expect(page.getByText("one at a time per")).toBeVisible();
  await shot("list");
  await page.getByText("Prompt").click();
  await expect(page.getByText("Review the pull request.")).toBeVisible();
  await shot("prompt");
});
