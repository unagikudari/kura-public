<script lang="ts">
  import { poll } from '#lib/poll.ts';
  // Slow SQL (kuralead 2026-12-04: 40 ms aim, over 200 ms an incident) as kura-cc-tagger's slow-query watch measures
  // it every 10 minutes on the canonical database: each statement's mean since the watch's previous run. Incidents are
  // red, the 40–200 ms watch list amber, always with their label; background statements (allowed up to 3 s) say so.
  import { untrack } from 'svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';

  let { active = true }: { active?: boolean } = $props();
  type Q = { queryid: number | string; mean_ms: number; calls: number; total_s: number; query: string; background: boolean; level: string };
  type Doc = { available: boolean; reason?: string; at?: number; age_s?: number | null; interval_s?: number | null;
               budgets_ms?: { aim: number; incident: number; background: number };
               incidents?: Omit<Q, 'level'>[]; watch?: Omit<Q, 'level'>[]; notified?: Record<string, string | number>;
               screen_requests?: R[] };
  // a request a viewer's screen made over its session and that took more than 200 ms (kura-api records it; numbers
  // and 64-hex ids in the route are /N) — notified at once (kuralead 12-04); DB statements go to the morning summary
  type R = { at: number; method: string; route: string; ms: number };
  let doc = $state<Doc | null>(null);
  let error = $state('');
  let loading = false;

  async function load() {
    if (loading) return;
    loading = true;
    try {
      const r = await fetch('/api/client-timing/slow-queries', { cache: 'no-store', signal: AbortSignal.timeout(10000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      doc = await r.json(); error = '';
    } catch (e) { error = `遅い SQL を読めません (${(e as Error).message})`; }
    finally { loading = false; }
  }
  $effect(() => {
    if (!active) return;
    untrack(() => void load());
    return poll(() => untrack(() => void load()));
  });

  const rows = $derived<Q[]>([
    ...(doc?.incidents ?? []).map(q => ({ ...q, level: q.background ? 'background' : 'incident' })),
    ...(doc?.watch ?? []).map(q => ({ ...q, level: 'watch' })),
  ]);
  const STATES = {
    of: (q: Q) => q.level,
    label: { incident: '200ms 超 (インシデント)', watch: '40〜200ms (追跡)', background: '裏の処理 (3 秒まで可)' },
    color: { incident: '#da3633', watch: '#d29922', background: '#6e7681' },
    order: ['incident', 'watch', 'background'],
  };
  const COLS: Column<Q>[] = [
    { key: '__state', title: '区分', value: q => q.level },
    { key: 'mean', title: '平均 (ms)', value: q => q.mean_ms, num: true, cell: meanCell },
    { key: 'calls', title: '回数', value: q => q.calls, num: true, cell: callsCell },
    { key: 'total', title: '合計 (秒)', value: q => q.total_s, num: true },
    { key: 'query', title: 'SQL (先頭)', value: q => q.query, cell: queryCell },
    { key: 'notified', title: '通知', value: q => doc?.notified?.[String(q.queryid)] ?? null, cell: notifiedCell },
    { key: 'id', title: 'queryid', value: q => String(q.queryid), cell: idCell },
  ];
  // the watch writes when it notified as unix seconds (or an ISO string): shown as the viewer's local time
  const when = (v: string | number | undefined) => {
    if (v == null) return '—';
    const d = typeof v === 'number' ? new Date(v * 1000) : new Date(v);
    if (isNaN(+d)) return String(v);
    const p = (n: number) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const screens = $derived((doc?.screen_requests ?? []).map((r, i) => ({ ...r, i })));
  const SCOLS: Column<R & { i: number }>[] = [
    { key: 'at', title: '時刻', value: r => r.at, num: true, cell: atCell },
    { key: 'ms', title: '時間 (ms)', value: r => r.ms, num: true, cell: msCell },
    { key: 'method', title: '方法', value: r => r.method },
    { key: 'route', title: '画面の要求 (API)', value: r => r.route, cell: routeCell },
  ];
  const ago = (s: number | null | undefined) => s == null ? '—' : s < 60 ? `${s} 秒前` : s < 3600 ? `${Math.round(s / 60)} 分前` : `${(s / 3600).toFixed(1)} 時間前`;
</script>

{#snippet meanCell(q: Q)}{q.mean_ms.toLocaleString(undefined, { maximumFractionDigits: 1 })}{/snippet}
{#snippet callsCell(q: Q)}{q.calls.toLocaleString()}{/snippet}
{#snippet queryCell(q: Q)}<code class="sql">{q.query}</code>{/snippet}
{#snippet notifiedCell(q: Q)}{when(doc?.notified?.[String(q.queryid)])}{/snippet}
{#snippet idCell(q: Q)}<code class="qid">{q.queryid}</code>{/snippet}
{#snippet atCell(r: R)}{when(r.at)}{/snippet}
{#snippet msCell(r: R)}<span class="over">{Math.round(r.ms).toLocaleString()}</span>{/snippet}
{#snippet routeCell(r: R)}<code class="sql">{r.route}</code>{/snippet}

<section class="slow-queries" aria-labelledby="sq-title">
  <div class="head">
    <h2 id="sq-title">遅い SQL <span class="n">目標 {doc?.budgets_ms?.aim ?? 40}ms・{doc?.budgets_ms?.incident ?? 200}ms 超はインシデント</span></h2>
    <span class="meta">{#if doc?.available}測定 {ago(doc.age_s)}{#if doc.interval_s} · 前回から {Math.round(doc.interval_s / 60)} 分の平均{/if} · 10 分ごとに更新{/if}</span>
  </div>
  {#if error}<p class="err" role="alert">{error}</p>{/if}
  {#if doc && !doc.available}
    <p class="warn" role="status">遅い SQL の測定結果がありません ({doc.reason === 'not_written' ? 'まだ書かれていない' : doc.reason === 'unreadable' ? '読めない' : '形式が違う'})。「遅い SQL なし」ではありません。</p>
  {:else if doc}
    <h3>画面の要求 <span class="n">ブラウザの画面が待った API で 200ms を超えたもの (直近 10 件) — その場で通知</span></h3>
    {#if !screens.length}<p class="ok" role="status">200ms を超えた画面の要求はありません (直近)。</p>
    {:else}
      <DataTable rows={screens} columns={SCOLS} key={(r) => r.i} label="遅かった画面の要求"
                 search={(r) => `${r.method} ${r.route}`} initialSort="at" initialDesc={true} rowClass={() => 'red'} />
    {/if}
    <h3>DB の文 <span class="n">前回の測定からの平均 — 毎朝のまとめで報告</span></h3>
    {#if !rows.length}<p class="ok" role="status">40ms を超える SQL はありません (前回の測定から)。</p>{/if}
    {#if rows.length}
      <DataTable {rows} columns={COLS} key={(q) => String(q.queryid)} label="遅い SQL" states={STATES}
                 search={(q) => `${q.query} ${q.queryid}`} initialSort="mean" initialDesc={true}
                 rowClass={(q) => (q.level === 'incident' ? 'red' : '')} />
    {/if}
  {/if}
</section>

<style>
  .slow-queries { --crit: #da3633; display: block; margin-top: 20px; }
  .head { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; margin-bottom: 8px; }
  h2 { font-size: 1rem; margin: 0; }
  .n, .meta { color: var(--muted); font-size: .8rem; font-weight: normal; }
  .meta { margin-left: auto; }
  h3 { font-size: .9rem; margin: 14px 0 6px; }
  .slow-queries :global(.over) { color: #ffa198; font-weight: 600; }
  .err { color: #ffa198; } .warn { color: #f2cc60; } .ok { color: #7ee787; }
  .slow-queries :global(tr.red) { background: color-mix(in srgb, var(--crit) 10%, transparent); }
  .slow-queries :global(code.sql) { font-size: .78rem; white-space: pre-wrap; word-break: break-word; }
  .slow-queries :global(code.qid) { font-size: .72rem; color: var(--muted); }
</style>
