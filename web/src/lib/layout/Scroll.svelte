<script lang="ts">
  // The one place that scrolls inside itself (§3): a wide table sideways, a long list in a panel. Named for screen
  // readers and reachable by keyboard; touch scrolling is the browser's own (no touch-action here).
  import type { Snippet } from 'svelte';
  let { as = 'div', axis = 'x', maxBlock = '', label = '', children, class: cls = '', ...rest }:
    { as?: string; axis?: 'x' | 'y' | 'both'; maxBlock?: string; label?: string; children?: Snippet; class?: string; [k: string]: unknown } = $props();
</script>

<svelte:element this={as} class="scroll {axis} {cls}" style:--max-block={maxBlock || 'none'} role={label ? 'region' : undefined}
  aria-label={label || undefined} tabindex={label ? 0 : undefined} {...rest}>{@render children?.()}</svelte:element>

<style>
  .scroll { max-inline-size: 100%; max-block-size: var(--max-block); min-width: 0; overscroll-behavior: contain; }
  .x { overflow-x: auto; overflow-y: hidden; }
  .y { overflow-y: auto; overflow-x: hidden; }
  .both { overflow: auto; }
</style>
