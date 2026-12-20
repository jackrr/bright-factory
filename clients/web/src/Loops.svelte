<script lang="ts">
  import type { Loop } from "@bright-factory/protocol";
  import { Unauthorized } from "./api.ts";
  import { useApi } from "./context.ts";
  import MenuButton from "./MenuButton.svelte";
  import { ago } from "./ui.ts";

  const ctx = useApi();
  const { api } = ctx;

  let loops = $state<Loop[] | null>(null);
  let error = $state<string | null>(null);

  $effect(() => {
    api.loops().then(
      (l) => (loops = l.loops),
      (err) => (err instanceof Unauthorized ? ctx.signOut() : (error = String(err))),
    );
  });
</script>

<div class="view">
  <header class="bar">
    <MenuButton />
    <h1>Loops</h1>
  </header>
  <main class="scroll">
    {#if error}<p class="error pad">{error}</p>{/if}
    {#if loops === null}
      {#if !error}<p class="muted pad">Loading…</p>{/if}
    {:else if loops.length === 0}
      <p class="muted pad">No loops yet.</p>
    {:else}
      {#each loops as loop (loop.name)}
        <section class="loop">
          <div class="loop-head">
            <h2>{loop.name}</h2>
            <span class="chip">{loop.seeded ? "seeded" : "agent-made"}</span>
            {#if !loop.enabled}<span class="chip chip-failed">disabled</span>{/if}
          </div>
          <span class="meta">
            {loop.source} · {loop.harness ?? "default harness"}{loop.model ? ` · ${loop.model}` : ""}
          </span>

          <h3 class="label">Triggers</h3>
          <ul class="triggers">
            {#each loop.triggers as t, i (i)}
              <li>
                <code>{t.event}</code>
                {#each Object.entries(t.match) as [field, pattern] (field)}
                  <span class="meta"><code>{field}</code> ~ <code>{pattern}</code></span>
                {/each}
                <span class="meta">once per <code>{t.dedup}</code></span>
                {#if t.concurrency}
                  <span class="meta">one at a time per <code>{t.concurrency}</code></span>
                {/if}
              </li>
            {/each}
          </ul>

          <details>
            <summary class="label">Prompt</summary>
            <p class="text">{loop.prompt.trim()}</p>
          </details>

          <h3 class="label">Latest sessions</h3>
          {#if loop.runs.length === 0}
            <p class="muted">None yet.</p>
          {:else}
            <ul class="runs">
              {#each loop.runs as run (run.session.id)}
                <li>
                  <a href="/sessions/{run.session.id}">
                    <span class="title">{run.key}</span>
                    <span class="meta">{ago(run.session.created_at)}</span>
                    <span class="chip chip-{run.session.status}">{run.session.status}</span>
                  </a>
                </li>
              {/each}
            </ul>
          {/if}
        </section>
      {/each}
    {/if}
  </main>
</div>
