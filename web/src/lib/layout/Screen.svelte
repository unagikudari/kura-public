<script lang="ts">
  // A screen that scrolls inside itself (docs/notes/ui-layout-scroll.md §3.2): what stays at the top (header, tabs, a
  // toolbar) goes in `head`; the body is the screen's one main vertical scroll. It holds the ViewportLock itself, so a
  // screen writes no 100dvh, flex or overflow for this. `bodyClass` names the body for tests and code; style the
  // content inside it, not the body.
  import type { Snippet } from 'svelte';
  import ViewportLock from '#lib/components/ViewportLock.svelte';
  let { head, children, class: cls = '', bodyClass = '', pad = '0', busy = undefined, body = $bindable(), ...rest }:
    { head?: Snippet; children?: Snippet; class?: string; bodyClass?: string; pad?: string; busy?: boolean;
      body?: HTMLElement; [k: string]: unknown } = $props();
</script>

<ViewportLock />
<div class="screen {cls}" {...rest}>
  {@render head?.()}
  <div class="screen-body {bodyClass}" style:--pad={pad} aria-busy={busy} bind:this={body}>{@render children?.()}</div>
</div>

<style>
  .screen { position: relative; display: flex; flex-direction: column; block-size: 100dvh; min-width: 0; min-height: 0; }
  .screen-body { flex: 1; min-height: 0; min-width: 0; overflow-y: auto; overscroll-behavior: contain; padding: var(--pad); }
</style>
