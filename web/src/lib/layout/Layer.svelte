<script lang="ts" module>
  // The stacking levels in one table (§3): a screen names a level, never a z-index number.
  export const LEVELS = { sticky: 20, bar: 30, header: 50, popover: 100, card: 1000, zoom: 1001, toast: 1100 } as const;
  export type Level = keyof typeof LEVELS;
</script>

<script lang="ts">
  // Something laid over the page (§3): the phone card, the full-size view, a dialog. A layer never stops the page from
  // scrolling — only ViewportLock does (UI gate B); a cover scrolls itself if its content is taller. `center` puts one
  // panel in the middle with the page showing around it; `onoutside` is a tap on that surround (not on the panel).
  import type { Snippet } from 'svelte';
  let { as = 'div', level = 'popover', cover = true, center = false, onoutside, children, class: cls = '', ...rest }:
    { as?: string; level?: Level; cover?: boolean; center?: boolean; onoutside?: () => void; children?: Snippet; class?: string;
      [k: string]: unknown } = $props();
</script>

<svelte:element this={as} class="layer {cls}" class:cover class:center style:--z={LEVELS[level]} {...rest}
  onclick={(e: MouseEvent) => { if (onoutside && e.target === e.currentTarget) onoutside(); }}>{@render children?.()}</svelte:element>

<style>
  .layer { position: relative; z-index: var(--z); }
  .cover { position: fixed; inset: 0; overflow: auto; overscroll-behavior: contain; }
  .center { display: grid; place-items: center; padding: max(1rem, env(safe-area-inset-top)) max(.75rem, env(safe-area-inset-right))
            max(1rem, env(safe-area-inset-bottom)) max(.75rem, env(safe-area-inset-left)); background: #0007; }
</style>
