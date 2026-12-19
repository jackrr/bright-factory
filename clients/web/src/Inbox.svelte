<script lang="ts">
  import type { Conversation } from "@bright-factory/protocol";
  import { Unauthorized } from "./api.ts";
  import Composer from "./Composer.svelte";
  import { useApi } from "./context.ts";
  import { textOf } from "./live.ts";
  import { navigate } from "./router.svelte.ts";
  import { storage } from "./storage.ts";
  import { ago } from "./ui.ts";

  const ctx = useApi();
  const { api } = ctx;

  let conversations = $state<Conversation[] | null>(null);
  let titles = $state<Record<string, string>>({});
  let error = $state<string | null>(null);
  let connected = $state(true);
  let harnesses = $state<string[]>([]);
  let harness = $state<string | undefined>();
  let archived = $state(false);

  $effect(() => {
    api.harnesses().then(
      (h) => {
        harnesses = h.harnesses;
        harness ??= h.default ?? undefined;
      },
      (err) => (err instanceof Unauthorized ? ctx.signOut() : (error = String(err))),
    );
  });
  const requested = new Set<string>();

  $effect(() => {
    const showArchived = archived;
    conversations = null;
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = () =>
      api.inbox(showArchived).then(
        (inbox) => {
          if (!ctl.signal.aborted) conversations = inbox.conversations;
        },
        (err) => (err instanceof Unauthorized ? ctx.signOut() : (error = String(err))),
      );
    const reload = () => {
      clearTimeout(timer);
      timer = setTimeout(load, 250);
    };
    load();
    api
      .stream("/stream", {
        signal: ctl.signal,
        onEvent: reload,
        onConnected: (up) => {
          connected = up;
          if (up) reload();
        },
        onUnauthorized: ctx.signOut,
      })
      .catch((err) => (error = String(err)));
    return () => {
      clearTimeout(timer);
      ctl.abort();
    };
  });

  $effect(() => {
    for (const c of conversations ?? []) {
      const id = c.session.id;
      if (requested.has(id)) continue;
      requested.add(id);
      const cached = storage.get(`bright.title.${id}`);
      if (cached !== null) {
        titles[id] = cached;
        continue;
      }
      api.transcript(id).then(
        (tr) => {
          const first = tr.events.map((e) => textOf(e.message.parts)).find(Boolean);
          if (!first) {
            requested.delete(id);
            return;
          }
          const title = first.split("\n")[0].slice(0, 120);
          storage.set(`bright.title.${id}`, title);
          titles[id] = title;
        },
        () => requested.delete(id),
      );
    }
  });

  const needsMe = $derived(conversations?.filter((c) => c.attention === "needs-me").length ?? 0);
  $effect(() => {
    document.title = needsMe ? `(${needsMe}) Bright Factory` : "Bright Factory";
  });

  async function start(text: string) {
    const s = await api.start({ harness, parts: [{ type: "text", text }] });
    navigate(`/sessions/${s.id}`);
  }
</script>

<div class="view">
  <header class="bar">
    <h1>{archived ? "Archived" : "Inbox"}</h1>
    {#if !connected}<span class="offline">reconnecting…</span>{/if}
    <a class="link" href="/loops">Loops</a>
    <button class="link" onclick={() => (archived = !archived)}>
      {archived ? "Inbox" : "Archived"}
    </button>
    <button class="link" onclick={ctx.signOut}>Sign out</button>
  </header>
  <main class="scroll">
    {#if error}<p class="error">{error}</p>{/if}
    {#if conversations === null}
      <p class="muted pad">Loading…</p>
    {:else if conversations.length === 0}
      <p class="muted pad">{archived ? "Nothing archived." : "No conversations yet."}</p>
    {:else}
      <ul class="inbox">
        {#each conversations as c (c.session.id)}
          <li>
            <a href="/sessions/{c.session.id}" class="row attention-{c.attention}">
              <div class="row-main">
                <span class={["title", c.unread && "unread"]}>
                  {#if titles[c.session.id]}
                    {titles[c.session.id]}
                  {:else}
                    <span class="muted">{c.session.harness}</span>
                  {/if}
                </span>
                <span class="meta">
                  {c.session.harness}{c.tree.length > 0 ? ` · ${c.tree.length + 1} sessions` : ""} · {ago(
                    c.session.created_at,
                  )}
                </span>
              </div>
              <span class="chip chip-{c.attention}">{c.attention}</span>
            </a>
          </li>
        {/each}
      </ul>
    {/if}
  </main>
  <Composer placeholder="Start a conversation" onSend={start}>
    {#snippet options()}
      {#if harnesses.length > 1}
        <label class="harness">
          <span class="meta">Harness</span>
          <select bind:value={harness}>
            {#each harnesses as h (h)}<option value={h}>{h}</option>{/each}
          </select>
        </label>
      {/if}
    {/snippet}
  </Composer>
</div>
