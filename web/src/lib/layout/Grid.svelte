<script lang="ts">
  // A grid of cards (§3): as many columns of at least `min` as fit, one column on a phone — no breakpoint, no px.
  // fill keeps empty tracks, so three thumbnails stay thumbnail-sized instead of stretching across the row.
  import type { Snippet } from 'svelte';
  let { as = 'div', min = '12rem', gap = '.75rem', fill = false, children, class: cls = '', ...rest }:
    { as?: string; min?: string; gap?: string; fill?: boolean; children?: Snippet; class?: string; [k: string]: unknown } = $props();
</script>

<svelte:element this={as} class="grid {cls}" style:--min={min} style:--repeat={fill ? 'auto-fill' : 'auto-fit'} style:--gap={gap} {...rest}>{@render children?.()}</svelte:element>

<style>
  :where(ul, ol).grid { list-style: none; margin: 0; padding: 0; }
  .grid { display: grid; grid-template-columns: repeat(var(--repeat), minmax(min(100%, var(--min)), 1fr)); gap: var(--gap); min-width: 0; }
</style>
