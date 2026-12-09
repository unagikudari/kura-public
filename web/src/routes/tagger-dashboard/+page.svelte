<script lang="ts">
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { pushState } from '$app/navigation';
  import Header from '#lib/components/Header.svelte';
  import Screen from '#lib/layout/Screen.svelte';
  import Sidebar from '#lib/layout/Sidebar.svelte';
  import DashboardFocus from '#lib/components/DashboardFocus.svelte';
  import DashboardReviewHistory from '#lib/components/DashboardReviewHistory.svelte';
  import EvaluationPane from '#lib/components/EvaluationPane.svelte';
  import RuntimeSummary from '#lib/components/RuntimeSummary.svelte';
  import NodeActivity from '#lib/components/NodeActivity.svelte';
  import MeasurementArchive from '#lib/components/MeasurementArchive.svelte';
  import ReviewActions from '#lib/components/ReviewActions.svelte';
  import ReviewQueues from '#lib/components/ReviewQueues.svelte';
  import DashboardNav from '#lib/components/DashboardNav.svelte';
  import TaggerTags from '#lib/components/TaggerTags.svelte';
  import TaggerOps from '#lib/components/TaggerOps.svelte';
  import TaggerOverviewDetails from '#lib/components/TaggerOverviewDetails.svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';

  type Worker = {
    host: string; description?: string; release_id: number | null;
    verified?: boolean; detail?: string; reported_at: string | null;
    liveness?: 'active' | 'stale' | 'dead' | 'missing';
  };
  let snapshot = $state<{ nodes: Worker[]; unexpected: Worker[] } | null>(null);
  let loading = $state(false);
  let error = $state('');
  let updated = $state('');
  let controller: AbortController | null = null;
  let disposed = false;
  let mounted = $state(false);
  let overviewDetails = $state(false);
  const categories = [
    { id: 'overview', label: '概要', description: '本番の選択・改善処理・あなたへの確認依頼' },
    { id: 'review', label: '画像の確認', description: '確認依頼から画像を見て、あり・なし・判別できないを回答する' },
    { id: 'nodes', label: 'ノード', description: '各ノードの稼働状態と最終報告' },
    { id: 'tags', label: 'タグ・学習', description: 'タグごとの学習状況、精度、補正の推移' },
    { id: 'automation', label: '自動化', description: '再タグ付けと自動補正の進捗' },
    { id: 'held', label: '保留中', description: '学習が保留になった候補とその理由' },
    { id: 'activity', label: '処理実績', description: 'タガーごとの直近の処理量' },
    { id: 'evaluation', label: '画面の評価', description: '10基準の評価と利用者のコメント' },
    { id: 'settings', label: '設定', description: '学習と自動判定に使う閾値' },
  ];
  const primaryMenu = new Set(['overview','review','tags','evaluation']);
  let categoryId = $state('overview');
  const selected = $derived(categories.find(c => c.id === categoryId) ?? categories[0]);
  // every category renders itself on the dashboards' build (#94); the server-HTML frame is gone
  const showDetails = $derived(selected.id === 'overview' && overviewDetails);
  function selectCategory(event: MouseEvent, id: string) {
    if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (selected.id !== id) pushState(`/tagger-dashboard#${id}`, page.state);
    categoryId = id;
  }

  let reviewActions: { refresh: () => Promise<void> } | undefined = $state();
  let runtimeSummary: { refresh: () => Promise<void> } | undefined = $state();
  let measurements: { refresh: () => Promise<void> } | undefined = $state();
  let overviewBusy = $state(false);
  let overviewPanels: { refresh: () => Promise<void> } | undefined = $state();
  async function refreshOverview() {
    if (overviewBusy) return;
    overviewBusy = true;
    try {
      await Promise.all([reviewActions?.refresh(), runtimeSummary?.refresh(), measurements?.refresh(), refresh(), overviewPanels?.refresh()]);
    } finally { if (!disposed) overviewBusy = false; }
  }
  const labels = { active: '稼働中', stale: '報告が古い', dead: '1時間以上報告なし', missing: '未報告' };
  // The node table on the dashboards' build (#94): one DataTable, the state as colour and word; a node that reports but
  // is not registered is its own state, not a footnote row.
  type NodeRow = Worker & { st: string; i: number };  // i: a host can have one expected worker per profile
  const nodeRows = $derived<NodeRow[]>(snapshot ? [
    ...snapshot.nodes.map(n => ({ ...n, st: n.liveness ?? 'missing' })),
    ...snapshot.unexpected.map(n => ({ ...n, st: 'unexpected', description: '役割未登録' })),
  ].map((n, i) => ({ ...n, i })) : []);
  const NODE_STATES = {
    of: (n: NodeRow) => n.st,
    label: { ...labels, unexpected: '未登録ノードからの報告' } as Record<string, string>,
    color: { active: '#2ea043', stale: '#d29922', dead: '#da3633', missing: '#da3633', unexpected: '#a371f7' } as Record<string, string>,
    order: ['dead', 'missing', 'unexpected', 'stale', 'active'],
  };
  const NODE_COLS: Column<NodeRow>[] = [
    { key: '__state', title: '状態', value: n => n.st },
    { key: 'host', title: 'ノード', value: n => n.host, cell: nodeHostCell },
    { key: 'role', title: '役割', value: n => n.description ?? '', cell: nodeRoleCell },
    { key: 'release', title: 'Release', value: n => n.release_id ?? -1, num: true, cell: nodeReleaseCell },
    { key: 'verified', title: '検証', value: n => (n.reported_at ? (n.verified ? '確認済み' : '未確認') : '—') },
    { key: 'reported', title: '最終報告', value: n => n.reported_at ?? '', cell: nodeReportedCell },
    { key: 'detail', title: '詳細', value: n => n.detail ?? '', cell: nodeDetailCell },
  ];

  let nodesInFlight: Promise<void> | null = null;
  function refresh(): Promise<void> {
    if (nodesInFlight) return nodesInFlight;
    nodesInFlight = loadNodes().finally(() => { nodesInFlight = null; });
    return nodesInFlight;
  }
  async function loadNodes() {
    if (loading || disposed) return;
    loading = true;
    error = '';
    const request = new AbortController();
    controller = request;
    const timeout = setTimeout(() => request.abort(), 10000);
    try {
      const response = await fetch('/api/tagger-dashboard/nodes', { signal: request.signal, cache: 'no-store' });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (!Array.isArray(data.nodes) || !Array.isArray(data.unexpected)) throw new Error('応答形式が不正です');
      if (!disposed) {
        snapshot = data;
        updated = new Date().toLocaleTimeString();
      }
    } catch (cause) {
      if (!disposed) error = request.signal.aborted ? '取得がタイムアウトしました' : `取得できませんでした (${cause instanceof Error ? cause.message : '通信エラー'})`;
    } finally {
      clearTimeout(timeout);
      if (!disposed) loading = false;
      controller = null;
    }
  }
  onMount(() => {
    const syncCategory = () => { categoryId = window.location.hash.slice(1); };
    syncCategory();
    mounted = true;
    window.addEventListener('popstate', syncCategory);
    window.addEventListener('hashchange', syncCategory);
    const timer = setInterval(() => {
      if (document.hidden) return;
      if (selected.id === 'nodes') void refresh();
    }, 60000);
    return () => { disposed = true; clearInterval(timer); controller?.abort(); window.removeEventListener('popstate', syncCategory); window.removeEventListener('hashchange', syncCategory); };
  });
  $effect(() => { if (mounted && selected.id === 'nodes') void refresh(); });
</script>

<svelte:head><title>tagger — kura</title></svelte:head>

{#snippet nodeHostCell(n: NodeRow)}<b>{n.host}</b>{/snippet}
{#snippet nodeRoleCell(n: NodeRow)}<span class="role">{n.description || '—'}</span>{/snippet}
{#snippet nodeReleaseCell(n: NodeRow)}{n.release_id ?? '—'}{/snippet}
{#snippet nodeReportedCell(n: NodeRow)}{n.reported_at ? new Date(n.reported_at).toLocaleString() : '—'}{/snippet}
{#snippet nodeDetailCell(n: NodeRow)}<span class="role">{n.detail || '—'}</span>{/snippet}
<Screen>
  {#snippet head()}<Header />
  <DashboardNav />{/snippet}
  <Sidebar side="11.5rem" contentMin="60%" gap="0" sideFirst>
    {#snippet aside()}<aside class="sidebar">
      <div class="sidebar-title">tagger</div>
      <nav aria-label="tagger カテゴリ">
        {#snippet menuLink(category: typeof categories[number])}
          <a href={`/tagger-dashboard#${category.id}`} onclick={(event) => selectCategory(event, category.id)} class:current={selected.id === category.id} aria-current={selected.id === category.id ? 'page' : undefined}>
            <span>{category.label}</span>
            {#if category.id === 'nodes' && snapshot}<span class="count">{snapshot.nodes.length + snapshot.unexpected.length}</span>{/if}
          </a>
        {/snippet}
        {#each categories.filter(c => primaryMenu.has(c.id)) as category}
          {@render menuLink(category)}
        {/each}
        <details open={!primaryMenu.has(selected.id)}>
          <summary>運用詳細</summary>
          {#each categories.filter(c => !primaryMenu.has(c.id)) as category}
            {@render menuLink(category)}
          {/each}
        </details>
      </nav>
    </aside>{/snippet}
    <main class="content" class:focused={selected.id === "overview"} aria-labelledby={selected.id === 'overview' ? 'review-focus-title' : 'category-title'}>
      {#if selected.id === 'overview'}
        <DashboardFocus />
        <details class="focus-details" bind:open={overviewDetails}>
          <summary>詳細</summary>
          {#if overviewDetails}
            <nav aria-label="Tagger の詳細">
              {#each categories.filter(category => category.id !== 'overview') as category}
                <a href={`/tagger-dashboard#${category.id}`} onclick={(event) => selectCategory(event, category.id)}>{category.label}</a>
              {/each}
              <button onclick={refreshOverview} disabled={overviewBusy}>更新</button>
            </nav>
            <DashboardReviewHistory />
          {/if}
        </details>
      {:else}
      <div class="category-heading">
        <div><h1 id="category-title">{selected.label}</h1><p>{selected.description}</p></div>
      </div>
      {/if}
  <div hidden={selected.id !== 'nodes'}><NodeActivity active={selected.id === 'nodes'} /></div>
  <section hidden={selected.id !== 'nodes'} class="workers" aria-labelledby="workers-title">
    <div class="heading">
      <h2 id="workers-title">稼働ノード</h2>
      <span class="note">{updated ? `取得 ${updated} · 30秒ごとに更新` : '集計とは独立して読み込みます'}</span>
      <button onclick={() => refresh()} disabled={loading}>{loading ? '取得中…' : '更新'}</button>
    </div>
    {#if error}<p role="alert">{error}。{snapshot ? '前回取得した状態を表示しています。' : '更新ボタンで再試行できます。'}</p>{/if}
    {#if !snapshot}
      {#if !error}<p role="status">各ノードの状態を取得しています…</p>{/if}
    {:else}
      <div aria-busy={loading}>
        <DataTable rows={nodeRows} columns={NODE_COLS} key={n => n.i} label="タガーのノード" states={NODE_STATES}
                   initialSort="__state" search={n => `${n.host} ${n.description ?? ''} ${n.detail ?? ''}`}
                   empty="稼働予定ノードが登録されていません。" />
      </div>
    {/if}
  </section>
      <div hidden={selected.id !== 'tags'}><TaggerTags active={selected.id === 'tags'} /></div>
      {#each ['automation', 'held', 'activity', 'settings'] as const as sec (sec)}
        <div hidden={selected.id !== sec}><TaggerOps section={sec} active={selected.id === sec} /></div>
      {/each}
      <EvaluationPane active={selected.id === "evaluation"} />
      <ReviewQueues active={selected.id === "review"} />
      <div class="details" class:overview={selected.id === "overview"} hidden={!showDetails}>
        <ReviewActions bind:this={reviewActions} active={selected.id === "overview" && overviewDetails}>
          {#snippet runtime()}<RuntimeSummary bind:this={runtimeSummary} active={selected.id === "overview" && overviewDetails} /><details><summary>過去の測定記録</summary><MeasurementArchive bind:this={measurements} active={selected.id === "overview" && overviewDetails} /></details>{/snippet}
        </ReviewActions>
        <TaggerOverviewDetails bind:this={overviewPanels} active={showDetails} />
      </div>
    </main>
  </Sidebar>
</Screen>

<style>
  .content.focused { padding-block: 18px; }
  .focus-details { box-sizing: border-box; margin: 1.25rem 0 0; padding-inline: 20px; }
  .focus-details summary { cursor: pointer; }
  .focus-details nav { display: flex; flex-flow: row wrap; gap: .3rem; }

  .sidebar { block-size: 100%; border-right: 1px solid var(--line); background: var(--surface); padding: 20px 12px; box-sizing: border-box; }
  .sidebar-title { padding: 0 12px 16px; font-size: 18px; font-weight: 650; }
  nav { display: flex; flex-direction: column; gap: 4px; }
  nav a { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 12px; color: var(--text); text-decoration: none; border-radius: 6px; font-size: 14px; white-space: nowrap; }
  nav a:hover { background: #8881; }
  nav a.current { background: #b9955020; color: var(--accent); font-weight: 600; }
  nav a:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  nav summary { cursor: pointer; padding: 8px 12px; font-size: 13px; }
  .count { font-size: 12px; opacity: .65; }
  .category-heading { display: flex; gap: 16px; align-items: center; padding: 20px 24px 14px; border-bottom: 1px solid var(--line); }
  h1 { margin: 0; font-size: 22px; font-weight: 650; }
  h2 { margin: 0; font-size: 15px; }
  .category-heading p { margin: 6px 0 0; font-size: 13px; opacity: .65; }
  .workers { overflow: auto; padding: 20px 24px; }
  .heading { display: flex; align-items: center; flex-wrap: wrap; gap: 12px; }
  .note { font-size: 12px; opacity: .7; }
  button { min-height: 44px; margin-left: auto; flex-shrink: 0; padding: 4px 10px; border: 1px solid var(--line); border-radius: 5px; background: var(--background); color: var(--text); cursor: pointer; }
  p { font-size: 13px; }
  [role=alert] { color: #c57b22; }
  .role { color: var(--muted); font-size: .82rem; white-space: normal; }
  [hidden] { display: none !important; }
  @media (max-width: 37.5em) {
    .sidebar { padding: 8px; border-right: 0; border-bottom: 1px solid var(--line); }
    .sidebar-title { display: none; }
    nav { flex-direction: row; flex-wrap: wrap; overflow-x: visible; gap: 2px; }
    nav a { padding: 6px 9px; font-size: 13px; }
    .category-heading { padding: 16px; }
    h1 { font-size: 19px; }
    .workers { padding: 16px; }
  }
</style>
