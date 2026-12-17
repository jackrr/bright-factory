<script lang="ts">
  import type { ToolCall } from "./live.ts";

  let { call }: { call: ToolCall | undefined } = $props();
</script>

{#if call}
  <div class="tool tool-{call.status ?? 'pending'}">
    <span class="tool-kind">{call.kind ?? "tool"}</span>
    <span class="tool-title">{call.title ?? call.tool_call_id}</span>
    {#each call.paths ?? [] as path (path)}
      <code>{path}</code>
    {/each}
  </div>
{/if}
