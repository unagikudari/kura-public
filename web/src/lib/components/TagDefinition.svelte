<script lang="ts">
  // The tag being judged and what it means, above the card (owner 12-06: 『知らないタグを判定できない』). The words come
  // from tag.description only (docs/notes/judge-tag-description.md); never folded away: up to three lines, ▾ for the rest.
  // A tag without a description says so and carries data-tag-no-description, so the gaps can be counted.
  import { onMount } from 'svelte';
  let { name, description = null }: { name: string; description?: string | null } = $props();
  const text = $derived(description?.trim() || '');
  let box: HTMLParagraphElement | undefined = $state();
  let open = $state(false);
  let long = $state(false);
  function measure() { if (box && !open) long = box.scrollHeight > box.clientHeight + 1; }
  onMount(() => {
    const ro = new ResizeObserver(measure);
    if (box) ro.observe(box);
    return () => ro.disconnect();
  });
  $effect(() => { void text; open = false; queueMicrotask(measure); });
</script>

<div class="tagdef" data-tag-definition={name} data-tag-no-description={text ? undefined : ''}>
  <b class="name">{name}</b>
  <p bind:this={box} class="desc" class:open class:none={!text}>{text || '説明なし'}</p>
  {#if long || open}
    <button type="button" class="more" aria-expanded={open} onclick={() => { open = !open; }}>{open ? '▴ たたむ' : '▾ 続き'}</button>
  {/if}
</div>

<style>
  .tagdef { padding: .35rem .5rem; background: #161b22e6; border-bottom: 1px solid var(--line, #30363d); }
  .name { font-size: .95rem; overflow-wrap: anywhere; }
  .desc { margin: .15rem 0 0; font-size: .85rem; line-height: 1.35; overflow-wrap: anywhere;
          display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 3; line-clamp: 3; overflow: hidden; }
  .desc.open { display: block; -webkit-line-clamp: unset; line-clamp: unset; }
  .desc.none { color: var(--muted, #9ea7ae); }
  .more { min-height: 2rem; padding: 0 .5rem; background: none; border: 0; color: var(--accent, #58a6ff); font-size: .85rem; }
</style>
