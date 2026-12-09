<script lang="ts">
  import Header from '#lib/components/Header.svelte';
  import { invalidateAll } from '$app/navigation';
  import { t } from '#lib/i18n/index.ts';
  const m = t();
  const cm = m.pages.censorTwins;
  type Switch = { name: string; label: string; enabled: boolean; updatedAt: string | null; updatedBy: string | null };
  type Batch = { batch: string; scope: string; candidates: number; verified: number; rejected: number; verifier: string;
                 accepted_by: string | null; archived: number };
  type PoolRow = { pool_id: number; name: string | null; hidden: boolean; archived: number; posts: number;
                   twin_pools: { id: number; name: string | null }[] | null };
  type Body = { switches: Switch[]; archived: { recorded: number; inForce: number; always: number };
                batches: Batch[]; pools: PoolRow[] };
  let { data } = $props();
  const body = $derived(data.data as Body | null);
  let busy = $state<string | null>(null);
  let failed = $state(false);
  const when = (at: string | null) => at ? new Date(at).toLocaleString('ja-JP', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '';
  async function flip(s: Switch, event: Event) {
    const enabled = (event.target as HTMLInputElement).checked;
    busy = s.name; failed = false;
    try {
      const res = await fetch(`/m/settings/censored-twins/${s.name}`, {
        method: 'PUT', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ enabled }) });
      if (!res.ok) throw new Error(String(res.status));
      await invalidateAll();
    } catch { failed = true; (event.target as HTMLInputElement).checked = !enabled; }
    finally { busy = null; }
  }
  const count = (b: Body) => cm.archiveCount(b.archived.inForce, b.archived.recorded);
</script>
<svelte:head><title>{cm.title}</title></svelte:head>
<div class="page"><Header /><main>
  <a class="back" href="/settings">{cm.back}</a>
  <h1>{cm.heading}</h1>
  {#if data.state === 'forbidden'}<p class="notice">{cm.forbidden}</p>
  {:else if data.state === 'failed' || !body}<p class="notice">{cm.failed}</p>
  {:else}
    <p class="intro">{cm.intro}</p>
    <section>
      {#each body.switches as s (s.name)}
        <label class="switch">
          <span><strong>{s.label}</strong><small>{count(body)}{#if s.updatedBy} · {cm.changedBy(s.updatedBy, when(s.updatedAt))}{/if}</small></span>
          <input type="checkbox" checked={s.enabled} disabled={busy !== null} onchange={(e) => flip(s, e)} />
        </label>
      {/each}
      {#if busy}<p class="muted">{cm.saving}</p>{/if}
      {#if failed}<p class="notice">{cm.saveFailed}</p>{/if}
    </section>
    <section>
      <h2>{cm.batches}</h2>
      {#if body.batches.length === 0}<p class="muted">{cm.none}</p>{:else}
        <div class="scroll"><table>
          <thead><tr><th>{cm.batch}</th><th>{cm.scope}</th><th class="n">{cm.candidates}</th><th class="n">{cm.verified}</th><th>{cm.accepted}</th><th class="n">{cm.archived}</th></tr></thead>
          <tbody>{#each body.batches as b (b.batch)}<tr>
            <td>{b.batch}</td><td>{b.scope}</td><td class="n">{b.candidates}</td><td class="n">{b.verified}</td>
            <td>{b.accepted_by ?? cm.notAccepted}</td><td class="n">{b.archived}</td></tr>{/each}</tbody>
        </table></div>
      {/if}
    </section>
    {#if body.pools.length}
      <section>
        <h2>{cm.pools}</h2>
        <div class="scroll"><table>
          <thead><tr><th>{cm.pool}</th><th class="n">{cm.share}</th><th>{cm.twins}</th></tr></thead>
          <tbody>{#each body.pools as p (p.pool_id)}<tr>
            <td><a href={`/?q=${encodeURIComponent(`pool:${p.pool_id}`)}`}>{p.name ?? `#${p.pool_id}`}</a></td>
            <td class="n">{p.archived} / {p.posts}</td>
            <td>{(p.twin_pools ?? []).map((t) => t.name ?? `#${t.id}`).join(', ')}</td></tr>{/each}</tbody>
        </table></div>
      </section>
    {/if}
  {/if}
</main></div>
<style>
  .page { background:var(--background); }main { max-width:60rem;margin:0 auto;padding:16px; }.back { color:var(--muted);font-size:12px; }h1 { font-size:22px;margin:12px 0; }h2 { font-size:15px;margin:4px 0 10px; }
  section { border:1px solid var(--line);border-radius:8px;background:var(--surface);padding:16px;margin-bottom:16px; }.intro,.muted { color:var(--muted);font-size:13px;line-height:1.6; }.notice { color:#e0be82;font-size:13px; }
  .switch { display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:44px;cursor:pointer; }
  .switch + .switch { border-top:1px solid var(--line);padding-top:8px;margin-top:8px; }
  .switch span { display:flex;flex-direction:column;gap:2px;font-size:14px; }.switch small { color:var(--muted);font-size:12px; }
  input { width:1.375rem;height:22px;flex:none;accent-color:var(--accent); }
  .scroll { overflow-x:auto; }table { width:100%;border-collapse:collapse;font-size:13px; }
  th,td { text-align:left;padding:5px 8px;border-bottom:1px solid var(--line);white-space:nowrap; }th { color:var(--muted);font-weight:500; }.n { text-align:right;font-variant-numeric:tabular-nums; }
  td a { color:var(--text); }
  @media(max-width: 32.5em) { main { padding:12px; }section { padding:12px; } }
</style>
