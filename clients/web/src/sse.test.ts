import assert from "node:assert/strict";
import { test } from "node:test";
import { SseParser } from "./sse.ts";

test("parses events split across chunks", () => {
  const p = new SseParser();
  assert.deepEqual(p.feed("event: message\nid: 4\nda"), []);
  assert.deepEqual(p.feed('ta: {"a":1}\n\n'), [
    { event: "message", id: "4", data: '{"a":1}' },
  ]);
});

test("skips comments, joins data lines and defaults the event name", () => {
  const p = new SseParser();
  assert.deepEqual(p.feed(": ping\r\n\r\ndata: one\r\ndata:two\r\n\r\n"), [
    { event: "message", data: "one\ntwo" },
  ]);
});

test("a CRLF split across chunks is one line break", () => {
  const p = new SseParser();
  assert.deepEqual(p.feed("data: a\r"), []);
  assert.deepEqual(p.feed("\ndata: b\r\n\r\n"), [{ event: "message", data: "a\nb" }]);
});

test("an event without data is not dispatched", () => {
  assert.deepEqual(new SseParser().feed("event: session\n\n"), []);
});
