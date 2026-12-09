<script lang="ts">
  import { poll } from '#lib/poll.ts';
  // The index of every dashboard (owner 2026-12-05, #94: 入口は上の帯に 1 つ、個別の入口はここにまとめる). One row per
  // screen: its state now (colour and word), its one-line summary and alarms, and whether it is on the new build yet.
  import Header from '#lib/components/Header.svelte';
  import DashboardNav from '#lib/components/DashboardNav.svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';
  import { BOARDS, STATE_COLOR, STATE_LABEL, loadSummary, type Board, type CardState } from '#lib/dashboards.ts';

  type Row = Board & { card: CardState | null; st: string };
  let cards = $state<Record<string, CardState>>({});
  let error = $state('');
  let loaded = $state(false);
  $effect(() => {
    let live = true;
    const read = () => loadSummary().then(c => { if (live) { cards = c; error = ''; } })
      .catch(e => { if (live) error = `要約を読めません (${(e as Error).message})`; })
      .finally(() => { if (live) loaded = true; });
    read();
    const stop = poll(read);
    return () => { live = false; stop(); };
  });
  const rows = $derived<Row[]>(BOARDS.map(b => {
    const card = cards[b.key] ?? null;
    return { ...b, card, st: b.ops ? 'ops' : card?.state ?? 'none' };
  }));
  const STATES = {
    of: (r: Row) => r.st,
    label: { ...STATE_LABEL, none: '要約なし (旧画面)', ops: '操作の画面' } as Record<string, string>,
    color: { ...STATE_COLOR, none: '#30363d', ops: '#30363d' } as Record<string, string>,
    order: ['alarm', 'warn', 'unknown', 'ok', 'none', 'ops'],
  };
  const COLS: Column<Row>[] = [
    { key: '__state', title: '状態', value: r => r.st },
    { key: 'title', title: '画面', value: r => r.title, cell: titleCell },
    { key: 'line', title: 'いま', value: r => r.card?.line ?? '', cell: lineCell },
    { key: 'alarms', title: '異常・注意', value: r => (r.card?.alarms ?? []).reduce((n, a) => n + a.count, 0), num: true, cell: alarmsCell },
    { key: 'build', title: '作り', value: r => (r.current ? 'new' : 'old'), cell: buildCell },
  ];
</script>

<svelte:head><title>ダッシュボード — Kura</title></svelte:head>

{#snippet titleCell(r: Row)}<a class="board" href={r.href}>{r.title}</a>{#if r.what}<div class="sub">{r.what}</div>{/if}{/snippet}
{#snippet lineCell(r: Row)}{r.card?.line ?? '—'}{#if r.card}<div class="sub">要約 {r.card.ms}ms</div>{/if}{/snippet}
{#snippet alarmsCell(r: Row)}
  {#if r.card?.alarms.length}
    <ul class="alarms">{#each r.card.alarms as a (a.signal)}<li><a href={a.href}>{a.label}</a> <b>{a.count.toLocaleString()}</b></li>{/each}</ul>
  {:else}—{/if}
{/snippet}
{#snippet buildCell(r: Row)}{#if r.current}<span class="new">新しい作り</span>{:else if r.ops}<span class="sub">操作の画面</span>{:else}<span class="sub">旧画面 (順に移す)</span>{/if}{/snippet}

<Header showSearch={false} />
<DashboardNav />
<main class="index">
  <h1>ダッシュボード</h1>
  <p class="lead">Kura の画面の目次です。状態は各領域がいま答えた要約 (30 秒ごと)。赤・黄は行の『異常・注意』から該当の画面へ。</p>
  {#if error}<p class="err" role="alert">{error}</p>{/if}
  {#if loaded || rows.length}
    <DataTable {rows} columns={COLS} key={r => r.href} label="ダッシュボードの目次" states={STATES} initialSort="__state"
               search={r => `${r.title} ${r.what} ${r.card?.line ?? ''}`} empty="該当する画面はありません" />
  {/if}
</main>

<style>
  .index { padding: 0 20px 24px; }
  h1 { font-size: 1.25rem; margin: 16px 0 4px; }
  .lead { margin: 0 0 12px; color: var(--muted); font-size: .85rem; }
  .err { color: #f85149; }
  .board { font-weight: 600; }
  .sub { color: var(--muted); font-size: .8rem; }
  .alarms { margin: 0; padding: 0; list-style: none; font-size: .85rem; }
  .new { font-size: .8rem; border: 1px solid #2ea043; border-radius: 3px; padding: 0 5px; }
  @media (max-width: 30em) { .index { padding: 0 12px 16px; } }
</style>
