<script lang="ts">
  import { ApiError, Unauthorized } from "./api.ts";
  import Composer from "./Composer.svelte";
  import { useApi } from "./context.ts";
  import { apply, initial, lastSeq, tree, type Live } from "./live.ts";
  import PartView from "./Part.svelte";
  import MenuButton from "./MenuButton.svelte";
  import { navigate } from "./router.svelte.ts";
  import ToolCall from "./ToolCall.svelte";
  import { markdown, shortId } from "./ui.ts";

  let { id }: { id: string } = $props();

  const ctx = useApi();
  const { api } = ctx;

  let live = $state.raw<Live | null>(null);
  let error = $state<string | null>(null);
  let connected = $state(true);
  let showTree = $state(false);
  let note = $state<string | null>(null);
  let archived = $state(false);
  let traceUi = $state<string | null>(null);
  let scroller = $state<HTMLElement>();
  let pinned = true;

  $effect(() => {
    const ctl = new AbortController();
    const fail = (err: unknown) => {
      if (err instanceof Unauthorized) ctx.signOut();
      else error = err instanceof ApiError && err.status === 404 ? "No such session." : String(err);
    };
    const refresh = () =>
      api.conversation(id).then((c) => {
        if (ctl.signal.aborted) return;
        archived = c.archived;
        const fresh = initial(c);
        live = live
          ? { ...live, sessions: fresh.sessions, readSeq: Math.max(live.readSeq, fresh.readSeq) }
          : fresh;
      });
    let first = true;
    refresh()
      .then(() => {
        if (ctl.signal.aborted) return;
        return api.stream(`/sessions/${id}/stream`, {
          signal: ctl.signal,
          onEvent: (e) => {
            if (live) live = apply(live, e);
          },
          onConnected: (up) => {
            connected = up;
            if (up && !first) refresh().catch(fail);
            first = false;
          },
          onUnauthorized: ctx.signOut,
        });
      })
      .catch(fail);
    return () => ctl.abort();
  });

  $effect(() => {
    api.tracing().then((t) => (traceUi = t.ui_url), () => {});
  });

  const seq = $derived(live ? lastSeq(live) : 0);
  const readSeq = $derived(live?.readSeq ?? 0);

  $effect(() => {
    if (seq <= readSeq) return;
    const upTo = seq;
    const mark = () => {
      if (document.visibilityState === "visible") api.read(id, upTo).catch(() => {});
    };
    const t = setTimeout(mark, 500);
    document.addEventListener("visibilitychange", mark);
    return () => {
      clearTimeout(t);
      document.removeEventListener("visibilitychange", mark);
    };
  });

  $effect(() => {
    void live?.messages.length;
    void live?.turn;
    if (scroller && pinned) scroller.scrollTop = scroller.scrollHeight;
  });

  const session = $derived(live?.sessions[id]);
  const nodes = $derived(live ? tree(live) : []);

  const ACTIVE = new Set(["working", "needs-me", "waiting-on-parent"]);
  const active = $derived(nodes.some((n) => ACTIVE.has(n.session.status)));

  function act(fn: () => Promise<unknown>) {
    fn().catch((err) => {
      if (err instanceof Unauthorized) ctx.signOut();
      else note = err instanceof Error ? err.message : String(err);
    });
  }

  const halt = () => act(() => api.halt(id));

  const toggleArchived = () =>
    act(async () => {
      await api.archive(id, !archived);
      archived = !archived;
      if (archived) navigate("/");
    });

  let queued = $state<{ id: string; text: string }[]>([]);
  const waiting = $derived(
    queued.filter((q) => !live?.messages.some((m) => m.message.id === q.id)),
  );

  async function send(text: string, file?: File) {
    const r = file
      ? await api.photo(id, file, text || undefined)
      : await api.send(id, [{ type: "text", text }]);
    if (r.queued) queued = [...queued, { id: r.message.id, text: text || "Photo" }];
    note = null;
    pinned = true;
  }
</script>

{#snippet toolLogs(afterSeq: number)}
  {#each live?.toolLogs.filter((l) => l.afterSeq === afterSeq) ?? [] as log (log.ids[0])}
    <details class="tool-log">
      <summary>{log.ids.length} tool call{log.ids.length === 1 ? "" : "s"}</summary>
      {#each log.ids as callId (callId)}
        <ToolCall call={live?.toolCalls[callId]} />
      {/each}
    </details>
  {/each}
{/snippet}

{#if error}
  <div class="view">
    <header class="bar">
      <MenuButton />
      <h1>Conversation</h1>
    </header>
    <p class="error pad">{error}</p>
  </div>
{:else if !live || !session}
  <div class="view"><p class="muted pad">Loading…</p></div>
{:else}
  <div class="view">
    <header class="bar">
      <MenuButton />
      {#if session.parent_id}
        <a href="/sessions/{session.parent_id}" class="back" aria-label="Parent session">‹</a>
      {/if}
      <div class="bar-title">
        <h1>{session.harness}</h1>
        <span class="meta">{shortId(session.id)}{session.parent_id ? " · child session" : ""}</span>
      </div>
      {#if !connected}<span class="offline">reconnecting…</span>{/if}
      <span class="chip chip-{session.status}">{session.status}</span>
      {#if traceUi && session.trace_id}
        <a
          class="link"
          href="{traceUi}/redirects/traces/{session.trace_id}"
          target="_blank"
          rel="noopener noreferrer">Trace</a
        >
      {/if}
      <button class="link" onclick={toggleArchived}>{archived ? "Unarchive" : "Archive"}</button>
      {#if nodes.length > 1}
        <button class="link" onclick={() => (showTree = !showTree)} aria-expanded={showTree}>
          {nodes.length} sessions
        </button>
      {/if}
    </header>

    {#if showTree}
      <nav class="tree">
        <ul>
          {#each nodes as { session: s, depth } (s.id)}
            <li style:padding-left="{depth * 1.1}rem">
              <a href="/sessions/{s.id}" class={{ current: s.id === id }}>
                <span>{s.harness} <span class="meta">{shortId(s.id)}</span></span>
                <span class="chip chip-{s.status}">{s.status}</span>
              </a>
            </li>
          {/each}
        </ul>
      </nav>
    {/if}

    <main
      class="scroll timeline"
      bind:this={scroller}
      onscroll={(e) => {
        const el = e.currentTarget;
        pinned = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
      }}
    >
      {@render toolLogs(0)}
      {#each live.messages as { seq, message: m } (seq)}
        {@const mine = m.role === "user" && !m.sender_id}
        {@const fromOther = m.sender_id && m.sender_id !== m.session_id ? m.sender_id : undefined}
        <div class="msg msg-{mine ? 'me' : m.role}">
          {#if fromOther}
            <a class="sender" href="/sessions/{fromOther}">
              from {live.sessions[fromOther]?.harness ?? "session"} {shortId(fromOther)}
            </a>
          {/if}
          {#each m.parts as part, i (i)}
            <PartView {part} {live} plain={mine} />
          {/each}
          <time class="meta" datetime={m.created_at}>
            {new Date(m.created_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}
          </time>
        </div>
        {@render toolLogs(seq)}
      {/each}

      {#if live.turn.length > 0}
        <div class="msg msg-agent turn">
          {#each live.turn as segment, i (segment.kind === "tool" ? segment.id : i)}
            {#if segment.kind === "text"}
              <div class="md">{@html markdown(segment.text)}</div>
            {:else}
              <ToolCall call={live.toolCalls[segment.id]} />
            {/if}
          {/each}
        </div>
      {:else if session.status === "working"}
        <p class="muted typing">working…</p>
      {/if}
    </main>

    {#if note}
      <button class="note" onclick={() => (note = null)}>{note}</button>
    {/if}
    {#if waiting.length > 0}
      <div class="queued">
        {#each waiting as q (q.id)}
          <p class="queued-text">{q.text}</p>
        {/each}
        <span class="meta">Queued: goes in when the current turn ends.</span>
      </div>
    {/if}
    <Composer placeholder="Message {session.harness}" onSend={send} photo>
      {#snippet actions()}
        {#if waiting.length > 0}
          <button type="button" class="secondary" onclick={halt}>Send now</button>
        {:else if active}
          <button type="button" class="secondary danger" onclick={halt}>Halt</button>
        {/if}
      {/snippet}
    </Composer>
  </div>
{/if}
