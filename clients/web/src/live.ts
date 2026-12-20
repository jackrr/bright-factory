import type {
  Conversation,
  MessageEvent,
  Part,
  QuestionPart,
  Session,
  StreamEvent,
  ToolCallEvent,
} from "@bright-factory/protocol";

export type ToolCall = Omit<ToolCallEvent, "type" | "session_id">;

/** What the agent is doing in the current turn: streamed text and tool calls, in order. */
export type Segment = { kind: "text"; text: string } | { kind: "tool"; id: string };

/** A finished turn's tool calls, shown after the message with seq afterSeq (0: before all). */
export interface ToolLog {
  afterSeq: number;
  ids: string[];
}

/** One session's view: its transcript, its tree, and the turn in progress. */
export interface Live {
  sessionId: string;
  messages: MessageEvent[];
  sessions: Record<string, Session>;
  turn: Segment[];
  toolCalls: Record<string, ToolCall>;
  toolLogs: ToolLog[];
  readSeq: number;
}

export function initial(c: Conversation): Live {
  return {
    sessionId: c.session.id,
    messages: [],
    sessions: Object.fromEntries([c.session, ...c.tree].map((s) => [s.id, s])),
    turn: [],
    toolCalls: {},
    toolLogs: [],
    readSeq: c.read_seq,
  };
}

export function apply(live: Live, e: StreamEvent): Live {
  switch (e.type) {
    case "message": {
      if (live.messages.some((m) => m.seq >= e.seq)) {
        if (live.messages.some((m) => m.seq === e.seq)) return live;
        const messages = [...live.messages, e].sort((a, b) => a.seq - b.seq);
        return { ...live, messages };
      }
      const finished = e.message.role === "agent" && e.message.parts.some((p) => p.type === "text");
      const ended = finished ? endTurn(live) : live;
      return { ...ended, messages: [...live.messages, e] };
    }
    case "session": {
      const sessions = { ...live.sessions, [e.session.id]: e.session };
      const ended = e.session.id === live.sessionId && e.session.status !== "working";
      return { ...(ended ? endTurn(live) : live), sessions };
    }
    case "text-delta": {
      const last = live.turn.at(-1);
      const turn: Segment[] =
        last?.kind === "text"
          ? [...live.turn.slice(0, -1), { kind: "text", text: last.text + e.text }]
          : [...live.turn, { kind: "text", text: e.text }];
      return { ...live, turn };
    }
    case "tool-call": {
      const { type: _t, session_id: _s, ...update } = e;
      const known = e.tool_call_id in live.toolCalls;
      const merged = { ...live.toolCalls[e.tool_call_id], ...stripUndefined(update) };
      return {
        ...live,
        toolCalls: { ...live.toolCalls, [e.tool_call_id]: merged },
        turn: known ? live.turn : [...live.turn, { kind: "tool", id: e.tool_call_id }],
      };
    }
    case "read":
      return e.seq > live.readSeq ? { ...live, readSeq: e.seq } : live;
  }
}

/** Clears the turn, keeping its tool calls in toolLogs. */
function endTurn(live: Live): Live {
  const ids = live.turn.flatMap((s) => (s.kind === "tool" ? [s.id] : []));
  const toolLogs = ids.length ? [...live.toolLogs, { afterSeq: lastSeq(live), ids }] : live.toolLogs;
  return { ...live, turn: [], toolLogs };
}

export function lastSeq(live: Live): number {
  return live.messages.at(-1)?.seq ?? 0;
}

/** Decisions on approvals, by approval id, as posted in the transcript. */
export function decisions(live: Live): Map<string, "approved" | "denied"> {
  const out = new Map<string, "approved" | "denied">();
  for (const part of parts(live)) {
    if (part.type === "approval" && part.decision) out.set(part.approval_id, part.decision);
  }
  return out;
}

/** An approval can still be decided: undecided, and its session still waits on me. */
export function approvalOpen(live: Live, approvalId: string): boolean {
  return (
    !decisions(live).has(approvalId) && live.sessions[live.sessionId]?.status === "needs-me"
  );
}

/** A question may still be answered: its asker is still waiting and no answer is in view. */
export function questionOpen(live: Live, q: QuestionPart): boolean {
  const answered = parts(live).some((p) => p.type === "answer" && p.question_id === q.question_id);
  const asker = live.sessions[q.session_id]?.status;
  return !answered && (asker === "needs-me" || asker === "waiting-on-parent");
}

/** The session and its descendants, depth-first, oldest first, with their depth below it. */
export function tree(live: Live): { session: Session; depth: number }[] {
  const root = live.sessions[live.sessionId];
  return root ? nest(root, Object.values(live.sessions)) : [];
}

/** root and the sessions under it, depth first, oldest sibling first. */
export function nest(root: Session, sessions: Session[]): { session: Session; depth: number }[] {
  const children = new Map<string, Session[]>();
  for (const s of sessions) {
    if (s.parent_id === null) continue;
    children.set(s.parent_id, [...(children.get(s.parent_id) ?? []), s]);
  }
  const out: { session: Session; depth: number }[] = [];
  const walk = (s: Session, depth: number) => {
    out.push({ session: s, depth });
    const kids = (children.get(s.id) ?? []).sort((a, b) => a.created_at.localeCompare(b.created_at));
    for (const k of kids) walk(k, depth + 1);
  };
  walk(root, 0);
  return out;
}

export function textOf(ps: Part[]): string {
  return ps.flatMap((p) => (p.type === "text" ? [p.text] : [])).join("\n\n");
}

function parts(live: Live): Part[] {
  return live.messages.flatMap((m) => m.message.parts);
}

function stripUndefined<T extends object>(o: T): Partial<T> {
  return Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined)) as Partial<T>;
}
