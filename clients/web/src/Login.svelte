<script lang="ts">
  import { Api, Unauthorized } from "./api.ts";

  let { onToken }: { onToken: (token: string) => void } = $props();

  let token = $state("");
  let error = $state<string | null>(null);
  let busy = $state(false);

  async function submit(e: SubmitEvent) {
    e.preventDefault();
    const t = token.trim();
    if (!t) return;
    busy = true;
    error = null;
    try {
      await new Api(t).inbox();
      onToken(t);
    } catch (err) {
      error = err instanceof Unauthorized ? "Unknown device token." : String(err);
    } finally {
      busy = false;
    }
  }
</script>

<form class="login" onsubmit={submit}>
  <h1>Bright Factory</h1>
  <p class="muted">
    Paste this device's token. On the registry host: <code>sudo bright-registry add-device &lt;name&gt;</code>
  </p>
  <input
    type="password"
    autocomplete="current-password"
    placeholder="Device token"
    bind:value={token}
  />
  <button type="submit" disabled={busy || !token.trim()}>Sign in</button>
  {#if error}<p class="error">{error}</p>{/if}
</form>
