<script lang="ts">
  import { poll } from '#lib/poll.ts';
  // ノード別の稼働 (owner 2026-12-03 「trainerは忙しいかもしれない。ブリーフィングで他のノードの使用率の低下が見えるのでは」;
  // tonight trainer yielded 20:03–22:58 at GPU 0% and nobody noticed). Stage 1: each node's images per minute over
  // 24 h from Kura's own record (post_tag_audit) and its state now. A node that reports but tags nothing is red with
  // since when. GPU use and wait reasons per machine come from Review's Console (kuralead 12-03), not from here.
  // Dashboard policy (owner 12-03): full width, a table with sort and filters, colour only for state with its label.
  import { untrack } from 'svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';

  let { active = true }: { active?: boolean } = $props();
  type Node = {
    host: string; description: string | null; liveness: string; reported_at: string | null; release_id: number | null;
    state: string; per_min_now: number; per_min_pace: number; images_window: number; last_image_at: string | null;
    idle_from: string | null; idle_all_window: boolean; series: number[];
  };
  type Data = { server_now: string; hours: number; step_min: number; starts: string[]; nodes: Node[]; age_s?: number; query_ms?: number };
  let data = $state<Data | null>(null);
  let error = $state('');
  let loading = $state(false);

  const STATE: Record<string, { label: string; rank: number; red: boolean }> = {
    silent: { label: '報告が途絶えた', rank: 0, red: true },
    stopped: { label: '報告はあるが止まっている', rank: 1, red: true },
    missing: { label: '一度も報告がない', rank: 2, red: true },
    slow: { label: 'ふだんより遅い', rank: 3, red: false },
    working: { label: '稼働中', rank: 4, red: false },
  };
  async function load() {
    if (loading) return;
    loading = true;
    try {
      const r = await fetch('/api/tagger-dashboard/node-activity', { cache: 'no-store', signal: AbortSignal.timeout(30000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const value = await r.json();
      // the first answer after an API start is still being computed (never waited on): ask again shortly
      if (value.warming) { setTimeout(() => untrack(() => void load()), value.retry_ms ?? 2000); return; }
      data = value; error = '';
    } catch (e) { error = `ノードの稼働を読めません (${(e as Error).message})`; }
    finally { loading = false; }
  }
  $effect(() => {
    if (!active) return;
    // untrack: load() reads `loading`; tracked, every load would re-run this effect and start another one
    untrack(() => void load());
    return poll(() => untrack(() => void load()));
  });

  const now = $derived(data ? Date.parse(data.server_now) : Date.now());
  const hm = (iso: string | null) => {
    if (!iso) return '—';
    const d = new Date(iso), p = (n: number) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const ago = (iso: string | null) => {
    if (!iso) return '—';
    const m = Math.max(0, Math.round((now - Date.parse(iso)) / 60000));
    return m < 60 ? `${m} 分前` : m < 2880 ? `${Math.floor(m / 60)} 時間 ${m % 60} 分前` : `${Math.round(m / 1440)} 日前`;
  };
  function since(n: Node): string {
    if (!STATE[n.state]?.red) return '';
    if (n.idle_all_window) return `${data?.hours ?? 24} 時間以上`;
    return n.idle_from ? `${hm(n.idle_from)} から (${ago(n.idle_from).replace('前', '')})` : '—';
  }

  // the table: the dashboards' shared DataTable (sort, state legend with labels, text filter, full width)
  const STATES = $derived({
    of: (n: Node) => n.state,
    label: Object.fromEntries(Object.entries(STATE).map(([k, v]) => [k, v.label])),
    color: { silent: '#da3633', stopped: '#da3633', missing: '#da3633', slow: '#d29922', working: '#2ea043' },
    order: Object.keys(STATE),
  });
  const COLS: Column<Node>[] = [
    { key: 'host', title: 'ノード', value: n => n.host, cell: hostCell },
    { key: '__state', title: '状態', value: n => STATE[n.state]?.rank ?? 9 },
    { key: 'now', title: 'いま (枚/分)', value: n => n.per_min_now, num: true },
    { key: 'pace', title: 'ふだん (枚/分)', value: n => n.per_min_pace, num: true },
    { key: 'window', title: '24時間の枚数', value: n => n.images_window, num: true, cell: countCell },
    { key: 'since', title: '止まってから', value: n => n.idle_all_window ? 0 : n.idle_from ? Date.parse(n.idle_from) : null, num: true, cell: sinceCell },
    { key: 'last', title: '最後の1枚', value: n => n.last_image_at ? Date.parse(n.last_image_at) : null, num: true, cell: lastCell },
    { key: 'reported', title: '最終報告', value: n => n.reported_at ? Date.parse(n.reported_at) : null, num: true, cell: reportedCell },
  ];
  const red = $derived((data?.nodes ?? []).filter(n => STATE[n.state]?.red));
  // charts: the red ones first, then by name
  const ordered = $derived([...(data?.nodes ?? [])].sort((a, b) => (STATE[a.state]?.rank ?? 9) - (STATE[b.state]?.rank ?? 9) || a.host.localeCompare(b.host)));

  // small multiples: one chart per node, its own scale (a drop is relative to the node's own pace), stopped runs shaded
  const W = 288, H = 64;
  function path(series: number[], step: number, max: number, close: boolean) {
    const y = (v: number) => H - 2 - (v / step / max) * (H - 6);
    const pts = series.map((v, i) => `${(i / (series.length - 1)) * W},${y(v).toFixed(1)}`);
    return close ? `M0,${H} L${pts.join(' L')} L${W},${H} Z` : `M${pts.join(' L')}`;
  }
  function gaps(n: Node): { from: number; to: number }[] {
    // runs of empty steps of 30 minutes or more while the node was expected to work
    const out: { from: number; to: number }[] = [];
    const s = n.series, minRun = Math.max(1, 30 / (data?.step_min ?? 5));
    let i = 0;
    while (i < s.length) {
      if (s[i] === 0) { let j = i; while (j < s.length && s[j] === 0) j++; if (j - i >= minRun) out.push({ from: i, to: j }); i = j; }
      else i++;
    }
    return out;
  }
  let hover = $state<{ host: string; i: number; x: number } | null>(null);
  function move(e: PointerEvent, host: string, len: number) {
    const box = (e.currentTarget as HTMLElement).getBoundingClientRect();
    const i = Math.max(0, Math.min(len - 1, Math.round(((e.clientX - box.left) / box.width) * (len - 1))));
    hover = { host, i, x: (i / (len - 1)) * 100 };
  }
</script>

{#snippet hostCell(n: Node)}<strong>{n.host}</strong><small class="role">{n.description ?? (n.liveness === 'unexpected' ? '役割未登録' : '')}</small>{/snippet}
{#snippet countCell(n: Node)}{n.images_window.toLocaleString()}{/snippet}
{#snippet sinceCell(n: Node)}{since(n) || '—'}{/snippet}
{#snippet lastCell(n: Node)}{ago(n.last_image_at)}{/snippet}
{#snippet reportedCell(n: Node)}{ago(n.reported_at)}{/snippet}

<section class="node-activity" aria-labelledby="na-title">
  <div class="tools">
    <h2 id="na-title">ノード別の稼働 <span class="n">過去 {data?.hours ?? 24} 時間・{data?.step_min ?? 5} 分ごと</span></h2>
    <span class="meta">{#if data}取得 {ago(new Date(now - (data.age_s ?? 0) * 1000).toISOString())} · 1分ごとに更新{/if}</span>
    <button onclick={load} disabled={loading}>{loading ? '取得中…' : '更新'}</button>
  </div>
  {#if error}<p class="err" role="alert">{error}{data ? '。前回の値を表示しています。' : ''}</p>{/if}
  {#if red.length}
    <p class="alarm" role="status">
      <strong>止まっているノード {red.length} 台:</strong>
      {#each red as n, i (n.host)}{i ? '、' : ''}{n.host} ({STATE[n.state].label}・{since(n)}){/each}
      — GPU と待機の理由は Review の Console で確かめてください。
    </p>
  {/if}
  {#if !data && !error}<p role="status">各ノードの稼働を読み込んでいます…</p>{/if}
  {#if data}
    <DataTable rows={data.nodes} columns={COLS} key={(n) => n.host} label="ノード別の稼働" states={STATES}
               search={(n) => `${n.host} ${n.description ?? ''}`} initialSort="__state"
               rowClass={(n) => (STATE[n.state]?.red ? 'red' : '')} empty="この条件のノードはありません" />
    <div class="multiples">
      {#each ordered as n (n.host)}
        {@const max = Math.max(1, ...n.series.map(v => v / data!.step_min))}
        <figure class="card" class:red={STATE[n.state]?.red}>
          <figcaption><strong>{n.host}</strong> <span class="badge s-{n.state}">{STATE[n.state]?.label}</span>
            <span class="scale">最大 {max.toFixed(0)} 枚/分</span></figcaption>
          <div class="plot" role="img" aria-label={`${n.host} の過去${data.hours}時間の枚/分。いま ${n.per_min_now}、ふだん ${n.per_min_pace}`}
               onpointermove={(e) => move(e, n.host, n.series.length)} onpointerleave={() => hover = null}>
            <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">
              {#each gaps(n) as g}
                <rect class="gap" x={(g.from / (n.series.length - 1)) * W} y="0" width={Math.max(1, ((g.to - g.from) / (n.series.length - 1)) * W)} height={H}></rect>
              {/each}
              <line class="grid" x1="0" x2={W} y1={H - 2} y2={H - 2}></line>
              <path class="area" d={path(n.series, data.step_min, max, true)}></path>
              <path class="line" d={path(n.series, data.step_min, max, false)}></path>
              {#if hover?.host === n.host}<line class="cross" x1={(hover.i / (n.series.length - 1)) * W} x2={(hover.i / (n.series.length - 1)) * W} y1="0" y2={H}></line>{/if}
            </svg>
            {#if hover?.host === n.host}
              <div class="tip" style={hover.x > 60 ? `right:${100 - hover.x}%` : `left:${hover.x}%`}>{hm(data.starts[hover.i])} · {(n.series[hover.i] / data.step_min).toFixed(1)} 枚/分{n.series[hover.i] === 0 ? ' (0 枚)' : ''}</div>
            {/if}
          </div>
          <div class="axis"><span>{hm(data.starts[0])}</span>{#if gaps(n).length}<span class="gap-label">赤帯 = 30分以上 0 枚</span>{/if}<span>いま</span></div>
        </figure>
      {/each}
    </div>
  {/if}
</section>

<style>
  .node-activity { --good: #2ea043; --warn: #d29922; --crit: #da3633; --neutral: #6e7681; display: block; padding: 0 20px 20px; }
  .tools { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin: 4px 0 10px; }
  h2 { font-size: 1rem; margin: 0; }
  .n, .meta, .scale { color: var(--muted); font-size: .8rem; font-weight: normal; }
  .meta { margin-left: auto; }
  .alarm { margin: 0 0 10px; padding: 8px 12px; border: 1px solid var(--crit); border-left-width: 4px; border-radius: 6px; background: color-mix(in srgb, var(--crit) 12%, transparent); }
  .err { color: #ffa198; }
  .badge { font-size: .74rem; padding: 1px 7px; border-radius: 5px; border: 1px solid var(--c); color: var(--text); white-space: nowrap; }
  .badge::before { content: ''; display: inline-block; width: .5rem; height: 8px; border-radius: 2px; background: var(--c); margin-right: 5px; }
  .node-activity :global(tr.red) { background: color-mix(in srgb, var(--crit) 10%, transparent); }
  .node-activity :global(small.role) { display: block; color: var(--muted); font-size: .72rem; }
  .s-working { --c: var(--good); } .s-slow { --c: var(--warn); } .s-stopped, .s-silent, .s-missing { --c: var(--crit); }
  .multiples { display: grid; grid-template-columns: repeat(auto-fill, minmax(23.75rem, 1fr)); gap: 12px; margin-top: 14px; }
  .card { margin: 0; padding: 8px 10px; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); min-width: 0; }
  .card.red { border-color: var(--crit); }
  figcaption { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 4px; }
  .scale { margin-left: auto; }
  .plot { position: relative; height: 72px; touch-action: pan-y; }
  svg { width: 100%; height: 100%; display: block; overflow: visible; }
  .line { fill: none; stroke: var(--accent); stroke-width: 2; vector-effect: non-scaling-stroke; stroke-linejoin: round; }
  .area { fill: var(--accent); opacity: .14; }
  .gap { fill: var(--crit); opacity: .22; }
  .grid { stroke: var(--line); stroke-width: 1; vector-effect: non-scaling-stroke; }
  .cross { stroke: var(--text); stroke-width: 1; opacity: .5; vector-effect: non-scaling-stroke; }
  .tip { position: absolute; top: -6px; transform: translateY(-100%); background: var(--surface-raised); border: 1px solid var(--line); border-radius: 6px; padding: 2px 8px; font-size: .75rem; white-space: nowrap; pointer-events: none; z-index: 2; }
  .axis { display: flex; justify-content: space-between; color: var(--muted); font-size: .7rem; margin-top: 2px; }
  .gap-label { color: var(--text); }
  @media (max-width: 30em) { .node-activity { padding: 0 12px 16px; } .multiples { grid-template-columns: 1fr; } }
</style>
