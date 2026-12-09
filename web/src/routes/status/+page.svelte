<script lang="ts">
  // 稼働 on the dashboards' build (#94 step 5): the nav strip, full width, tiles for the intake and one DataTable for
  // the cards installed extensions add (an extension's task states, …), sortable and searchable like every other board.
  import { onMount } from 'svelte';
  import Header from '#lib/components/Header.svelte';
  import Row from '#lib/layout/Row.svelte';
  import Grid from '#lib/layout/Grid.svelte';
  import DashboardNav from '#lib/components/DashboardNav.svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';

  interface PipelineStatus {
    totalPosts: number;
    /** true when totalPosts is the planner's estimate (shown as 約) */
    totalEstimated?: boolean;
    uploads1h: number;
    uploads24h: number;
    latestPost: { id: number; created: string; source: string | null } | null;
    poolCount: number;
    newPools24h: number;
    /** cards installed extensions add */
    extensions?: { title: string; extension?: string; stats: { label: string; value: number; color?: string }[] }[];
  }
  type Stat = { area: string; label: string; value: number; color?: string; i: number };

  let data = $state<PipelineStatus | null>(null);
  let error = $state('');
  let updated = $state('');
  let loading = $state(false);

  async function load() {
    if (loading) return;
    loading = true;
    try {
      const res = await fetch('/api/pipeline/status', { cache: 'no-store', signal: AbortSignal.timeout(10_000) });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      data = await res.json();
      error = '';
      updated = new Date().toLocaleTimeString('ja-JP');
    } catch (e) {
      error = `読めません (${(e as Error).message})`;
    } finally { loading = false; }
  }

  onMount(() => {
    void load();
    const t = setInterval(() => { if (!document.hidden) void load(); }, 60_000);
    return () => clearInterval(t);
  });

  const n = (v: number) => v.toLocaleString('ja-JP');
  function ago(iso: string): string {
    const mins = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 60_000));
    if (mins < 60) return `${mins} 分前`;
    const h = Math.floor(mins / 60);
    return h < 48 ? `${h} 時間 ${mins % 60} 分前` : `${Math.floor(h / 24)} 日前`;
  }

  const stats = $derived<Stat[]>((data?.extensions ?? []).flatMap(c => c.stats.map(s => ({ area: c.title, ...s })))
    .map((s, i) => ({ ...s, i })));
  const COLS: Column<Stat>[] = [
    { key: 'area', title: '区分', value: s => s.area },
    { key: 'label', title: '項目', value: s => s.label },
    { key: 'value', title: '件数', value: s => s.value, num: true, cell: valueCell },
  ];
</script>

<svelte:head><title>稼働 — Kura</title></svelte:head>

{#snippet valueCell(s: Stat)}<b style:color={s.color}>{n(s.value)}</b>{/snippet}

<Header showSearch={false} />
<DashboardNav />
<main class="status">
  <Row gap="12px" style="margin-top:16px">
    <h1>稼働</h1>
    <span class="note">{updated ? `取得 ${updated} · 15 秒ごとに更新` : ''}</span>
    <button type="button" class="refresh" onclick={() => load()} disabled={loading}>{loading ? '取得中…' : '更新'}</button>
  </Row>
  <p class="lead">取り込みの量と、拡張 (取得など) の作業の状態。</p>
  {#if error}<p class="err" role="alert">{error}{data ? '。前回の値を表示しています。' : ''}</p>{/if}
  {#if data}
    <Grid fill min="12.5rem" gap="8px" data-status-tiles>
      <div class="tile"><b>{n(data.uploads1h)}</b><span>取り込み / 1 時間</span></div>
      <div class="tile"><b>{n(data.uploads24h)}</b><span>取り込み / 24 時間</span></div>
      <div class="tile"><b>{data.totalEstimated ? '約 ' : ''}{n(data.totalPosts)}</b><span>画像の総数</span></div>
      <div class="tile"><b>{n(data.newPools24h)}</b><span>新しい pool / 24 時間</span></div>
      <div class="tile"><b>{n(data.poolCount)}</b><span>pool の総数</span></div>
      <div class="tile latest">
        {#if data.latestPost}
          <b><a href={`/post/${data.latestPost.id}`}>#{data.latestPost.id}</a></b>
          <span>最新の取り込み · {ago(data.latestPost.created)}</span>
          {#if data.latestPost.source}<span class="src" title={data.latestPost.source}>{data.latestPost.source}</span>{/if}
        {:else}<b>—</b><span>最新の取り込み</span>{/if}
      </div>
    </Grid>
    <h2>拡張の作業</h2>
    <DataTable rows={stats} columns={COLS} key={s => s.i} label="拡張の作業の件数" initialSort="area"
               search={s => `${s.area} ${s.label}`} empty="作業を報告する拡張はありません" />
  {:else if !error}
    <p class="note" role="status">読み込み中…</p>
  {/if}
</main>

<style>
  .status { padding: 0 20px 24px; }
  h1 { font-size: 1.25rem; margin: 0; }
  h2 { font-size: 15px; margin: 20px 0 8px; }
  .lead { margin: 4px 0 12px; color: var(--muted); font-size: .85rem; }
  .note { font-size: 12px; color: var(--muted); }
  .refresh { margin-left: auto; padding: 4px 12px; border: 1px solid var(--line); border-radius: 5px;
    background: var(--background); color: var(--text); cursor: pointer; }
  .err { color: #f85149; font-size: 13px; }
  .tile { border: 1px solid var(--line); border-radius: 6px; padding: 8px 12px; font-size: 12px; color: var(--muted);
    display: flex; flex-direction: column; min-width: 0; }
  .tile b { font-size: 22px; color: var(--text); }
  .tile.latest { grid-column: span 2; }
  .src { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  @media (max-width: 30em) { .status { padding: 0 12px 16px; } .tile.latest { grid-column: auto; } }
</style>
