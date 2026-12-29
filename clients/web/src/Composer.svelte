<script lang="ts">
  import type { Snippet } from "svelte";

  let {
    placeholder,
    onSend,
    options,
    actions,
    photo = false,
  }: {
    placeholder: string;
    onSend: (text: string, file?: File) => Promise<unknown>;
    options?: Snippet;
    actions?: Snippet;
    photo?: boolean;
  } = $props();

  let text = $state("");
  let file = $state<File | null>(null);
  let preview = $state<string | null>(null);
  let busy = $state(false);
  let error = $state<string | null>(null);

  function picked(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const f = input.files?.[0];
    input.value = "";
    if (!f) return;
    if (preview) URL.revokeObjectURL(preview);
    file = f;
    preview = URL.createObjectURL(f);
  }

  function clearPhoto() {
    if (preview) URL.revokeObjectURL(preview);
    file = null;
    preview = null;
  }

  async function submit(e?: Event) {
    e?.preventDefault();
    const t = text.trim();
    if ((!t && !file) || busy) return;
    busy = true;
    error = null;
    try {
      await onSend(t, file ?? undefined);
      text = "";
      clearPhoto();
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
  {#if file}
    <div class="attach-preview">
      {#if preview}<img src={preview} alt="" />{/if}
      <span class="meta">{file.name}</span>
      <button type="button" class="secondary" onclick={clearPhoto} aria-label="Remove photo">
        ✕
      </button>
    </div>
  {/if}
  <div class="composer-row">
    {#if photo}
      <label class="attach" title="Attach a photo">
        <input type="file" accept="image/*" aria-label="Attach photo" onchange={picked} />
        <svg
          viewBox="0 0 24 24"
          width="16"
          height="16"
          fill="none"
          stroke="currentColor"
          stroke-width="2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true">
          <path
            d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"
          />
        </svg>
      </label>
    {/if}
    <textarea
      rows="1"
      {placeholder}
      bind:value={text}
      onkeydown={(e) => {
        if (e.key === "Enter" && !e.shiftKey && !e.isComposing) submit(e);
      }}
    ></textarea>
    {@render actions?.()}
    <button type="submit" disabled={busy || (!text.trim() && !file)}>Send</button>
  </div>
</form>