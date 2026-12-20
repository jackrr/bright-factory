<script lang="ts">
  import type { Conversation } from "@bright-factory/protocol";
  import { Unauthorized } from "./api.ts";
  import { useApi } from "./context.ts";
  import { nest } from "./live.ts";
  import { menu } from "./menu.svelte.ts";
  import { navigate, router } from "./router.svelte.ts";
  import SessionRow from "./SessionRow.svelte";
  import { sections, waiting, type LoopSection } from "./sidebar.ts";

  const ctx = useApi();
  const { api } = ctx;

  let conversations = $state<Conversation[] | null>(null);
  let error = $state<string | null>(null);
  let connected = $state(true);
  let archived = $state(false);
  let open = $state<Record<string, boolean>>({});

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

  const current = $derived(router.route.name === "session" ? router.route.id : null);
  const grouped = $derived(sections(conversations ?? []));

  const needsMe = $derived(
    archived ? 0 : (conversations?.filter((c) => c.attention === "needs-me").length ?? 0),
  );
  $effect(() => {
    document.title = needsMe ? `(${needsMe}) Bright Factory` : "Bright Factory";
  });

  const holds = (c: Conversation, id: string | null) =>
    id !== null && (c.session.id === id || c.tree.some((s) => s.id === id));

  const treeAuto = (c: Conversation) =>
    c.tree.some((s) => s.id === current || s.status === "needs-me");

  const loopAuto = (s: LoopSection) =>
    s.conversations.some((c) => waiting(c, current) || holds(c, current));

  const isOpen = (key: string, auto: boolean) => open[key] ?? auto;

  function archive(c: Conversation) {
    const id = c.session.id;
    api.archive(id, !archived).then(
      () => {
        conversations = conversations?.filter((x) => x.session.id !== id) ?? null;
        if (!archived && holds(c, current)) navigate("/");
      },
      (err) => (err instanceof Unauthorized ? ctx.signOut() : (error = String(err))),
    );
  }
</script>

<svelte:window onkeydown={(e) => e.key === "Escape" && (menu.open = false)} />

{#snippet conversation(c: Conversation)}
  {@const expanded = c.tree.length > 0 && isOpen(c.session.id, treeAuto(c))}
  <li>
    <SessionRow
      session={c.session}
      status={c.attention}
      waiting={waiting(c, current)}
      current={c.session.id === current}
      title={c.loop_key ?? undefined}
      subs={c.tree.length > 0
        ? {
            count: c.tree.length,
            open: expanded,
            onToggle: () => (open[c.session.id] = !expanded),
          }
        : undefined}
      onArchive={() => archive(c)}
      {archived}
    />
    {#if expanded}
      {#each nest(c.session, c.tree).slice(1) as { session: s, depth } (s.id)}
        <SessionRow
          session={s}
          status={s.status}
          waiting={s.status === "needs-me"}
          current={s.id === current}
          {depth}
        />
      {/each}
    {/if}
  </li>
{/snippet}

<aside class={["sidebar", { open: menu.open }]}>
  <header class="bar">
    <h1>{archived ? "Archived" : "Inbox"}</h1>
    {#if !connected}<span class="offline">reconnecting…</span>{/if}
    <a class="link" href="/">New chat</a>
  </header>
  <nav class="scroll">
    {#if error}<p class="error pad">{error}</p>{/if}
    {#if conversations === null}
      <p class="muted pad">Loading…</p>
    {:else if conversations.length === 0}
      <p class="muted pad">{archived ? "Nothing archived." : "No conversations yet."}</p>
    {:else}
      <ul class="sessions">
        {#each grouped.mine as c (c.session.id)}
          {@render conversation(c)}
        {/each}
      </ul>
      {#each grouped.loops as s (s.loop)}
        {@const key = `loop:${s.loop}`}
        {@const expanded = isOpen(key, loopAuto(s))}
        {@const count = s.conversations.filter((c) => waiting(c, current)).length}
        <section class="loop-section">
          <button
            class={["section-head", { waiting: count > 0 }]}
            aria-expanded={expanded}
            onclick={() => (open[key] = !expanded)}
          >
            <span class="twisty">{expanded ? "▾" : "▸"}</span>
            <span class="section-name">{s.loop}</span>
            <span class="meta">{count > 0 ? `${count} new · ` : ""}{s.conversations.length}</span>
          </button>
          {#if expanded}
            <ul class="sessions">
              {#each s.conversations as c (c.session.id)}
                {@render conversation(c)}
              {/each}
            </ul>
          {/if}
        </section>
      {/each}
    {/if}
  </nav>
  <footer class="sidebar-foot">
    <a class="link" href="/loops">Loops</a>
    <button class="link" onclick={() => (archived = !archived)}>
      {archived ? "Inbox" : "Archived"}
    </button>
    <button class="link" onclick={ctx.signOut}>Sign out</button>
  </footer>
</aside>
{#if menu.open}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="backdrop" onclick={() => (menu.open = false)}></div>
{/if}
