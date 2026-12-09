<script lang="ts">
  // The one way a screen stops the page from scrolling (owner 12-06: a screen's :global(html, body) overflow:hidden
  // stayed in the document and froze every other page). While this is mounted <html> carries data-viewport-lock and
  // app.css holds html/body still; when it unmounts the mark goes and the page scrolls again. Counted, because the next
  // screen mounts before the previous one unmounts. Use it only on a screen that scrolls inside itself.
  import { onMount } from 'svelte';

  onMount(() => {
    const root = document.documentElement;
    root.dataset.viewportLock = String(Number(root.dataset.viewportLock || 0) + 1);
    return () => {
      const left = Number(root.dataset.viewportLock || 1) - 1;
      if (left > 0) root.dataset.viewportLock = String(left);
      else delete root.dataset.viewportLock;
    };
  });
</script>
