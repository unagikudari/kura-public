<script lang="ts">
  // Vertical stack (docs/notes/ui-layout-scroll.md §3): children one under another with one gap. Screens do not write
  // flex/grid for this themselves.
  import type { Snippet } from 'svelte';
  let { as = 'div', gap = '.75rem', align = 'stretch', children, class: cls = '', ...rest }:
    { as?: string; gap?: string; align?: string; children?: Snippet; class?: string; [k: string]: unknown } = $props();
</script>

<svelte:element this={as} class="stack {cls}" style:--gap={gap} style:--align={align} {...rest}>{@render children?.()}</svelte:element>

<style>
  .stack { display: flex; flex-direction: column; gap: var(--gap); align-items: var(--align); min-width: 0; }
</style>
