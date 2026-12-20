<script lang="ts">
  import type { Session } from "@bright-factory/protocol";
  import { useApi } from "./context.ts";
  import { loadTitle, titles } from "./titles.svelte.ts";
  import { ago } from "./ui.ts";

  let {
    session,
    status,
    waiting,
    current,
    title,
    depth = 0,
    subs,
    onArchive,
    archived = false,
  }: {
    session: Session;
    status: string;
    waiting: boolean;
    current: boolean;
    title?: string;
    depth?: number;
    subs?: { count: number; open: boolean; onToggle: () => void };
    onArchive?: () => void;
    archived?: boolean;
  } = $props();

  const { api } = useApi();

  $effect(() => {
    if (!title) loadTitle(api, session.id);
  });

  const QUIET = new Set(["done", "idle"]);
</script>

<div class={["row", { current, waiting }]} style:--depth={depth}>
  {#if subs}
    <button
      class="twisty"
      aria-label="{subs.count} sub-session{subs.count === 1 ? '' : 's'}"
      aria-expanded={subs.open}
      onclick={subs.onToggle}>{subs.open ? "▾" : "▸"}</button
    >
  {:else}
    <span class="twisty"></span>
  {/if}
  <a href="/sessions/{session.id}" class="row-main" aria-current={current ? "page" : undefined}>
    <span class="title">{title ?? titles[session.id] ?? session.harness}</span>
    <span class="meta">
      {session.harness} · {ago(session.created_at)}
    </span>
  </a>
  {#if !QUIET.has(status)}<span class="chip chip-{status}">{status}</span>{/if}
  {#if onArchive}
    <button class="archive" aria-label={archived ? "Unarchive" : "Archive"} title={archived ? "Unarchive" : "Archive"} onclick={onArchive}>
      <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
        <rect x="3" y="4" width="18" height="4" rx="1" />
        <path d="M5 8v11a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V8" />
        <path d={archived ? "M12 17v-5m-2.5 2.5L12 12l2.5 2.5" : "M10 12h4"} />
      </svg>
    </button>
  {/if}
</div>
