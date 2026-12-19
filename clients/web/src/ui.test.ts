import assert from "node:assert/strict";
import { test } from "node:test";
import { linkify, markdown } from "./ui.ts";

test("linkify splits out URLs, leaving trailing punctuation as text", () => {
  assert.deepEqual(linkify("see https://a.example/x?y=1). ok"), [
    { text: "see " },
    { text: "https://a.example/x?y=1", url: "https://a.example/x?y=1" },
    { text: "). ok" },
  ]);
  assert.deepEqual(linkify("plain"), [{ text: "plain" }]);
});

test("markdown renders formatting and escapes raw HTML", () => {
  const html = markdown("# Hi\n\n**bold** `code` <script>x</script>\n\n- a\n- b");
  assert.match(html, /<h1>Hi<\/h1>/);
  assert.match(html, /<strong>bold<\/strong>/);
  assert.match(html, /<code>code<\/code>/);
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /<li>a<\/li>/);
});

test("markdown opens external links in a new tab, in-app links in place", () => {
  assert.match(markdown("https://a.example"), /<a href="https:\/\/a.example" target="_blank" rel="noopener noreferrer">/);
  assert.match(markdown("[s](/sessions/x)"), /<a href="\/sessions\/x">/);
  assert.doesNotMatch(markdown("[x](javascript:alert(1))"), /href="javascript/);
});
