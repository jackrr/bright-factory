<script lang="ts">
  import { Unauthorized } from "./api.ts";
  import Composer from "./Composer.svelte";
  import { useApi } from "./context.ts";
  import MenuButton from "./MenuButton.svelte";
  import { navigate } from "./router.svelte.ts";

  const ctx = useApi();
  const { api } = ctx;

  let harnesses = $state<string[]>([]);
  let harness = $state<string | undefined>();
  let error = $state<string | null>(null);

  $effect(() => {
    api.harnesses().then(
      (h) => {
        harnesses = h.harnesses;
        // The web GUI defaults to the assistant harness when the registry has one,
        // and to the registry's default otherwise.
        harness ??= h.harnesses.includes("assistant") ? "assistant" : (h.default ?? undefined);
      },
      (err) => (err instanceof Unauthorized ? ctx.signOut() : (error = String(err))),
    );
  });

  async function start(text: string, file?: File) {
    const s = await api.start({
      harness,
      parts: text ? [{ type: "text", text }] : [],
    });
    if (file) await api.photo(s.id, file);
    navigate(`/sessions/${s.id}`);
  }
</script>

<div class="view">
  <header class="bar">
    <MenuButton />
    <h1>New chat</h1>
  </header>
  <main class="scroll empty">
    {#if error}<p class="error pad">{error}</p>{/if}
    <p class="muted">What should we work on?</p>
  </main>
  <Composer placeholder="Start a conversation" onSend={start} photo>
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
