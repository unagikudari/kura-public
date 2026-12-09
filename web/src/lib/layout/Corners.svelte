<script lang="ts">
  // Marks over a picture (docs/notes/ui-layout-scroll.md §3): put inside the picture's box (position: relative), it lays
  // a stack in each corner and one in the middle. Marks in one corner stack instead of sitting on each other, and a
  // mark never positions itself. A corner is part of the picture: a click there is a click on the picture, unless the
  // mark is a control of its own.
  import type { Snippet } from 'svelte';
  let { tl, tr, bl, br, center, gap = '.2rem', inset = '.25rem', class: cls = '' }:
    { tl?: Snippet; tr?: Snippet; bl?: Snippet; br?: Snippet; center?: Snippet; gap?: string; inset?: string; class?: string } = $props();
</script>

<span class="corners {cls}" style:--gap={gap} style:--inset={inset}>
  {#if tl}<span class="c tl">{@render tl()}</span>{/if}
  {#if tr}<span class="c tr">{@render tr()}</span>{/if}
  {#if bl}<span class="c bl">{@render bl()}</span>{/if}
  {#if br}<span class="c br">{@render br()}</span>{/if}
  {#if center}<span class="c center">{@render center()}</span>{/if}
</span>

<style>
  .corners { position: absolute; inset: 0; pointer-events: none; z-index: 2; }
  .c { position: absolute; display: flex; flex-direction: column; gap: var(--gap); pointer-events: auto;
       max-inline-size: calc(100% - 2 * var(--inset)); min-width: 0; }
  .tl { top: var(--inset); left: var(--inset); align-items: flex-start; }
  .tr { top: var(--inset); right: var(--inset); align-items: flex-end; }
  .bl { bottom: var(--inset); left: var(--inset); align-items: flex-start; }
  .br { bottom: var(--inset); right: var(--inset); align-items: flex-end; }
  .center { inset: 0; max-inline-size: none; display: grid; place-items: center; pointer-events: none; }
</style>
