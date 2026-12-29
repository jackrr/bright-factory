<script lang="ts">
  import { useApi } from "./context.ts";

  let { src, name }: { src: string; name: string } = $props();

  const { api } = useApi();

  let url = $state<string | null>(null);
  let failed = $state(false);

  $effect(() => {
    let objectUrl: string | undefined;
    let live = true;
    api
      .blob(src)
      .then((u) => {
        objectUrl = u;
        if (live) url = u;
        else URL.revokeObjectURL(u);
      })
      .catch(() => {
        if (live) failed = true;
      });
    return () => {
      live = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  });
</script>

<figure class="photo">
  {#if url}
    <img src={url} alt={name} loading="lazy" />
  {:else if failed}
    <p class="meta">Photo unavailable</p>
  {/if}
  <figcaption class="meta">{name}</figcaption>
</figure>