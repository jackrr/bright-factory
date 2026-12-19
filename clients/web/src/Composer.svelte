<script lang="ts">
  import type { Snippet } from "svelte";

  let {
    placeholder,
    onSend,
    options,
    actions,
  }: {
    placeholder: string;
    onSend: (text: string) => Promise<unknown>;
    options?: Snippet;
    actions?: Snippet;
  } = $props();

  let text = $state("");
  let busy = $state(false);
  let error = $state<string | null>(null);

  async function submit(e?: Event) {
    e?.preventDefault();
    const t = text.trim();
    if (!t || busy) return;
    busy = true;
    error = null;
    try {
      await onSend(t);
      text = "";
    } catch (err) {
      error = err instanceof Error ? err.message : String(err);
    } finally {
      busy = false;
    }
  }
</script>

<form class="composer" onsubmit={submit}>
  {#if error}<p class="error">{error}</p>{/if}
  {@render options?.()}
  <div class="composer-row">
    <textarea
      rows="1"
      {placeholder}
      bind:value={text}
      onkeydown={(e) => {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) submit(e);
      }}
    ></textarea>
    {@render actions?.()}
    <button type="submit" disabled={busy || !text.trim()}>Send</button>
  </div>
</form>
