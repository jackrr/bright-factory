<script lang="ts">
  import { menu } from "./menu.svelte.ts";
</script>

<button class="menu" aria-label="Sessions" onclick={() => (menu.open = true)}>☰</button>
