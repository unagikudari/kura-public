<script lang="ts">
  // #342: one line per age tag above the age check — how often the tag is right, from the owner's answers on its
  // random sample (precision = child / answered, 95% interval), and how many of its posts are answered. Hidden when
  // the statistic is not there yet.
  import { onMount } from 'svelte';
  import { BASE } from '#lib/api.ts';
  type R = { tag: string; sample_child: number; sample_not_child: number; precision: number | null;
             precision_low: number | null; precision_high: number | null; answered_posts: number; tagged_posts: number };
  let rows = $state<R[]>([]);
  const pct = (v: number | null) => (v == null ? '—' : `${Math.round(v * 100)}%`);
  onMount(async () => {
    try {
      const r = await fetch(`${BASE}/api/age/tag-precision`, { cache: 'no-store', signal: AbortSignal.timeout(8000) });
      if (r.ok) rows = (await r.json()).rows ?? [];
    } catch { rows = []; }
  });
</script>

{#if rows.length}
  <ul class="precision" data-age-precision>
    {#each rows as r (r.tag)}
      {@const n = r.sample_child + r.sample_not_child}
      <li data-age-precision-tag={r.tag}><b>{r.tag}</b>:
        {#if n}抜き取り {n} のうち child {r.sample_child} — precision {pct(r.precision)} ({pct(r.precision_low)}–{pct(r.precision_high)}){:else}抜き取りの答えはまだ{/if}、答え
        {r.answered_posts.toLocaleString()} / {r.tagged_posts.toLocaleString()}</li>
    {/each}
  </ul>
{/if}

<style>
  .precision { list-style: none; margin: .25rem 0 .5rem; padding: 0; display: grid; gap: .15rem; font-size: .85rem; color: var(--muted, #9ea7ae); }
  .precision b { color: var(--text, #e6edf3); font-weight: 600; }
  .precision li { overflow-wrap: anywhere; }
</style>
