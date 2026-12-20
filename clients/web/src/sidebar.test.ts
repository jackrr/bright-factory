import type { Conversation } from "@bright-factory/protocol";
import assert from "node:assert/strict";
import { test } from "node:test";
import { sections, waiting } from "./sidebar.ts";

function convo(id: string, lastSeq: number | null, loop: string | null = null): Conversation {
  return {
    session: {
      id,
      parent_id: null,
      origin: loop ? "loop" : "me",
      harness: "echo",
      status: "idle",
      created_at: "2026-12-20T00:00:00Z",
    },
    tree: [],
    attention: "done",
    last_seq: lastSeq,
    read_seq: 0,
    unread: false,
    archived: false,
    loop,
    loop_key: loop && `${id}-key`,
  };
}

test("sections puts mine first and groups the rest by loop, newest activity first", () => {
  const { mine, loops } = sections([
    convo("a", 1),
    convo("r1", 9, "review"),
    convo("b", 5),
    convo("t1", 7, "triage"),
    convo("r2", 3, "review"),
    convo("c", null),
  ]);
  assert.deepEqual(mine.map((c) => c.session.id), ["b", "a", "c"]);
  assert.deepEqual(
    loops.map((s) => [s.loop, s.conversations.map((c) => c.session.id)]),
    [["review", ["r1", "r2"]], ["triage", ["t1"]]],
  );
});

test("waiting is needs-me, or unread when not open", () => {
  assert.equal(waiting(convo("a", 1)), false);
  assert.equal(waiting({ ...convo("a", 1), unread: true }), true);
  assert.equal(waiting({ ...convo("a", 1), unread: true }, "a"), false);
  assert.equal(waiting({ ...convo("a", 1), attention: "needs-me" }, "a"), true);
  assert.equal(waiting({ ...convo("a", 1), attention: "needs-me" }), true);
});
