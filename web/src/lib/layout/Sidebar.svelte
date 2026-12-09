<script lang="ts">
  // Main content with a side panel (§3). The side keeps its width (`side`, relative) while the main part has at least
  // `contentMin` of the row; narrower than that, the side drops under (or over, with sideFirst) — no breakpoint.
  import type { Snippet } from 'svelte';
  let { as = 'div', side: sideWidth = '18rem', contentMin = '55%', gap = '1rem', sideFirst = false, aside, children, class: cls = '', ...rest }:
    { as?: string; side?: string; contentMin?: string; gap?: string; sideFirst?: boolean; aside?: Snippet; children?: Snippet; class?: string;
      [k: string]: unknown } = $props();
</script>

<svelte:element this={as} class="with-sidebar {cls}" class:side-first={sideFirst} style:--side={sideWidth} style:--content-min={contentMin} style:--gap={gap} {...rest}>
  <div class="side">{@render aside?.()}</div>
  <div class="main">{@render children?.()}</div>
</svelte:element>

<style>
  .with-sidebar { display: flex; flex-wrap: wrap; gap: var(--gap); min-width: 0; }
  .side { flex-basis: var(--side); flex-grow: 1; min-width: 0; order: 2; }
  /* no min-width: 0 here — it is the same property as min-inline-size and would cancel it, so the side never dropped */
  .main { flex-basis: 0; flex-grow: 999; min-inline-size: var(--content-min); order: 1; }
  .side-first .side { order: 0; }
</style>
