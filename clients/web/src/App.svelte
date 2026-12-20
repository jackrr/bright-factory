<script lang="ts">
  import { Api } from "./api.ts";
  import Conversation from "./Conversation.svelte";
  import { setApi } from "./context.ts";
  import Login from "./Login.svelte";
  import Loops from "./Loops.svelte";
  import { menu } from "./menu.svelte.ts";
  import NewChat from "./NewChat.svelte";
  import { follow, router } from "./router.svelte.ts";
  import Sidebar from "./Sidebar.svelte";
  import { storage } from "./storage.ts";

  const TOKEN_KEY = "bright.token";

  let token = $state(storage.get(TOKEN_KEY));
  const api = $derived(token ? new Api(token) : null);

  setApi({
    get api() {
      return api!;
    },
    signOut() {
      storage.remove(TOKEN_KEY);
      token = null;
    },
  });

  function signIn(t: string) {
    storage.set(TOKEN_KEY, t);
    token = t;
  }

  $effect(() => {
    void router.route;
    menu.open = false;
  });
</script>

{#if !api}
  <Login onToken={signIn} />
{:else}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="app" onclick={follow}>
    <Sidebar />
    <div class="pane">
      {#if router.route.name === "session"}
        {#key router.route.id}
          <Conversation id={router.route.id} />
        {/key}
      {:else if router.route.name === "loops"}
        <Loops />
      {:else}
        <NewChat />
      {/if}
    </div>
  </div>
{/if}
