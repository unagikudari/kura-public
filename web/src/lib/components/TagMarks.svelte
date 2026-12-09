<script lang="ts">
  // Beside a tag name (#250): where the tag came from, and ⚡N when the tagger and people disagreed on it N times.
  // Hover (or tap: it is a button) shows the directions and releases. View-only — nothing to answer here.
  import { originText, tagDisagreements, type TagProvenance } from '#lib/tagProvenance.ts';

  // still: inside another button (the review's group options) — no nested button, the title carries the detail.
  let { provenance, tag, origin = true, still = false }: { provenance: TagProvenance | null; tag: string; origin?: boolean; still?: boolean } = $props();
  const o = $derived(origin ? originText(provenance, tag) : null);
  const d = $derived(tagDisagreements(provenance, tag));
  let open = $state(false);
</script>

{#if o || d.n}
  <span class="tag-marks" data-tag-marks={tag}>
    {#if o}<span class="origin {o.tone}" title={o.label} aria-label={'出どころ: ' + o.label} data-origin={o.tone}>{o.mark}</span>{/if}
    {#if d.n && still}
      <span class="dis" title={d.lines.join('\n')} data-disagreements={d.n} aria-label={`タガーと食い違い ${d.n} release: ${d.lines.join('、')}`}>⚡{d.n}</span>
    {:else if d.n}
      <button type="button" class="dis" aria-expanded={open} title={d.lines.join('\n')} data-disagreements={d.n}
        aria-label={`タガーと食い違い ${d.n} release: ${d.lines.join('、')}`}
        onclick={(e) => { e.stopPropagation(); open = !open; }}>⚡{d.n}</button>
      {#if open}<span class="dis-lines" role="note">{#each d.lines as l (l)}<span>{l}</span>{/each}</span>{/if}
    {/if}
  </span>
{/if}

<style>
  .tag-marks { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 3px; min-width: 0; max-width: 100%; }
  .origin { font-size: 10px; line-height: 1; padding: 2px 3px; border-radius: 3px; border: 1px solid currentColor; opacity: .85; }
  .origin.human { color: #7ee2a8; }
  .origin.tagger { color: #8ab4ff; }
  .origin.source { color: #e0b36a; }
  .origin.unknown { color: #9aa0a6; }
  .origin.candidate { color: #c9b8ff; border-style: dashed; }
  .dis { font-size: 11px; line-height: 1; padding: 2px 4px; border-radius: 3px; border: 1px solid #d29922; color: #ffd27a;
    background: rgba(210, 153, 34, .12); cursor: pointer; }
  /* in the flow under the tag (a popover is clipped by the scrolling tag list and covers the next tag) */
  .dis-lines { flex-basis: 100%; display: grid; gap: 2px; padding: 4px 6px; border-radius: 5px; background: rgba(18, 20, 25, .97);
    border: 1px solid #555; font-size: 12px; color: #ddd; white-space: normal; overflow-wrap: anywhere; text-shadow: none; }
</style>
