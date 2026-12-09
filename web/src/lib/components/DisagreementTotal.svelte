<script lang="ts">
  // The image as a whole (#250, owner 12-05): only the total of tagger disagreements, hidden at 0. Its title lists the
  // tags; the per-tag marks sit beside the tag names (TagMarks).
  import { tagProvenance, KIND, type TagProvenance } from '#lib/tagProvenance.ts';

  let { postId, provenance = undefined }: { postId: number; provenance?: TagProvenance | null } = $props();
  let loaded = $state<TagProvenance | null>(null);
  $effect(() => {
    if (provenance !== undefined) return;
    const id = postId;
    loaded = null;
    tagProvenance(id).then(p => { if (id === postId) loaded = p; });
  });
  const p = $derived(provenance !== undefined ? provenance : loaded);
  const events = $derived(p?.disagreements.events ?? 0);
  const list = $derived(p?.disagreements.tags.map(t => `${t.tag}: ${KIND[t.kind] ?? t.kind} — ${t.n} release`).join('\n') ?? '');
</script>

{#if events > 0}
  <span class="dis-total" title={list} data-disagreement-total={events}>⚡ タガーと食い違い 計 {events} 回 (release ごと)</span>
{/if}

<style>
  .dis-total { display: inline-flex; align-items: center; font-size: 12px; padding: 2px 8px; border-radius: 10px;
    border: 1px solid #d29922; color: #ffd27a; white-space: nowrap; }
</style>
