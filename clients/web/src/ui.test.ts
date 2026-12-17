import assert from "node:assert/strict";
import { test } from "node:test";
import { linkify } from "./ui.ts";

test("linkify splits out URLs, leaving trailing punctuation as text", () => {
  assert.deepEqual(linkify("see https://a.example/x?y=1). ok"), [
    { text: "see " },
    { text: "https://a.example/x?y=1", url: "https://a.example/x?y=1" },
    { text: "). ok" },
  ]);
  assert.deepEqual(linkify("plain"), [{ text: "plain" }]);
});
