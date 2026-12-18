import assert from "node:assert/strict";
import { test } from "node:test";
import type { Conversation, Message, Part, Session, StreamEvent } from "@bright-factory/protocol";
import { apply, approvalOpen, initial, lastSeq, questionOpen, tree, type Live } from "./live.ts";

function session(id: string, over: Partial<Session> = {}): Session {
  return {
    id,
    parent_id: null,
    origin: "me",
    harness: "assistant",
    status: "working",
    created_at: `2026-12-16T00:00:0${id.length}Z`,
    ...over,
  };
}

function conversation(root: Session, tree: Session[] = []): Conversation {
  return {
    session: root,
    tree,
    attention: "working",
    last_seq: null,
    read_seq: 0,
    unread: false,
    archived: false,
  };
}

function message(seq: number, role: Message["role"], parts: Part[], sid = "a"): StreamEvent {
  return {
    type: "message",
    seq,
    message: { id: `m${seq}`, session_id: sid, role, created_at: "", parts },
  };
}

const text = (t: string): Part => ({ type: "text", text: t });

function run(live: Live, ...events: StreamEvent[]): Live {
  return events.reduce(apply, live);
}

test("messages are kept in seq order without duplicates", () => {
  const live = run(
    initial(conversation(session("a"))),
    message(2, "user", [text("two")]),
    message(1, "user", [text("one")]),
    message(2, "user", [text("two")]),
  );
  assert.deepEqual(live.messages.map((m) => m.seq), [1, 2]);
  assert.equal(lastSeq(live), 2);
});

test("deltas and tool calls build the turn until the agent's reply arrives", () => {
  let live = run(
    initial(conversation(session("a"))),
    { type: "text-delta", session_id: "a", text: "Let me " },
    { type: "text-delta", session_id: "a", text: "look." },
    { type: "tool-call", session_id: "a", tool_call_id: "t1", title: "Read x", status: "pending" },
    { type: "tool-call", session_id: "a", tool_call_id: "t1", status: "completed" },
  );
  assert.deepEqual(live.turn, [
    { kind: "text", text: "Let me look." },
    { kind: "tool", id: "t1" },
  ]);
  assert.deepEqual(live.toolCalls.t1, { tool_call_id: "t1", title: "Read x", status: "completed" });

  live = apply(live, message(3, "agent", [text("Let me look. Done.")]));
  assert.deepEqual(live.turn, []);
  assert.equal(live.toolCalls.t1.title, "Read x");
});

test("an approval is open until decided or the turn ends", () => {
  const ask = message(1, "agent", [{ type: "approval", approval_id: "p", action: "rm" }]);
  let live = run(initial(conversation(session("a", { status: "needs-me" }))), ask);
  assert.ok(approvalOpen(live, "p"));

  const decided = run(
    live,
    message(2, "user", [{ type: "approval", approval_id: "p", action: "rm", decision: "denied" }]),
  );
  assert.ok(!approvalOpen(decided, "p"));

  live = apply(live, { type: "session", session: session("a", { status: "idle" }) });
  assert.ok(!approvalOpen(live, "p"));
});

test("a child's question is open while the child waits", () => {
  const child = session("bb", { parent_id: "a", status: "waiting-on-parent" });
  const q = { type: "question", question_id: "q", session_id: "bb", text: "which?" } as const;
  let live = run(initial(conversation(session("a"), [child])), message(1, "agent", [q]));
  assert.ok(questionOpen(live, q));

  live = apply(live, { type: "session", session: { ...child, status: "working" } });
  assert.ok(!questionOpen(live, q));
});

test("tree nests sessions under their parents, oldest first", () => {
  const live = initial(
    conversation(session("a"), [
      session("ccc", { parent_id: "a" }),
      session("bb", { parent_id: "a" }),
      session("dddd", { parent_id: "bb" }),
    ]),
  );
  assert.deepEqual(
    tree(live).map((n) => [n.session.id, n.depth]),
    [["a", 0], ["bb", 1], ["dddd", 2], ["ccc", 1]],
  );
});
