<script lang="ts">
  // A row that wraps (§3): buttons, chips, a toolbar. It never runs sideways off the page — it wraps; a row that must
  // stay one line goes in a Scroll.
  import type { Snippet } from 'svelte';
  let { as = 'div', gap = '.5rem', align = 'center', justify = 'flex-start', children, class: cls = '', ...rest }:
    { as?: string; gap?: string; align?: string; justify?: string; children?: Snippet; class?: string; [k: string]: unknown } = $props();
</script>

<svelte:element this={as} class="row {cls}" style:--gap={gap} style:--align={align} style:--justify={justify} {...rest}>{@render children?.()}</svelte:element>

<style>
  .row { display: flex; flex-wrap: wrap; gap: var(--gap); align-items: var(--align); justify-content: var(--justify); min-width: 0; }
</style>
