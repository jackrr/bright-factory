import type { Conversation } from "@bright-factory/protocol";

export interface LoopSection {
  loop: string;
  conversations: Conversation[];
}

/** The conversation needs me, or has a message I haven't read and don't have open. */
export function waiting(c: Conversation, open: string | null = null): boolean {
  return c.attention === "needs-me" || (c.unread && c.session.id !== open);
}

/** Mine first, then one section per loop; newest activity first in each, and across loops. */
export function sections(conversations: Conversation[]): { mine: Conversation[]; loops: LoopSection[] } {
  const sorted = [...conversations].sort(newestFirst);
  const loops = new Map<string, Conversation[]>();
  const mine: Conversation[] = [];
  for (const c of sorted) {
    if (c.loop === null) mine.push(c);
    else loops.set(c.loop, [...(loops.get(c.loop) ?? []), c]);
  }
  return { mine, loops: [...loops].map(([loop, conversations]) => ({ loop, conversations })) };
}

function newestFirst(a: Conversation, b: Conversation): number {
  return (b.last_seq ?? 0) - (a.last_seq ?? 0) || b.session.created_at.localeCompare(a.session.created_at);
}
