<script lang="ts">
  import { poll } from '#lib/poll.ts';
  // タグ・学習 on the dashboards' build (#94 step 2): the tag table the tagger frame used to render as server HTML, now
  // one DataTable — sort on any column, filter by text, the group as colour and word. The rows come from
  // /api/tagger-dashboard?part=tags&format=json, which builds each row with the same code as the old table and sends
  // its rich cells (badges, the evaluation chart, the next step) as the server rendered them, so both say the same.
  import { untrack } from 'svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';

  let { active = true }: { active?: boolean } = $props();
  type Group = { key: string; label: string; color: string; next: string };
  type Row = {
    tag: string; role: string; group: string; group_label: string; serving: boolean; st: string[];
    precision: number | null; corrections: number; violations: number; unwanted_present: number; wanted_missing: number;
    pos: number; neg: number; auto_add: number; auto_rm: number; man_add: number; man_rm: number;
    rounds: number; round_pct: number; reap: number; task: { action?: string; owner?: string; reason?: string } | null;
    html: { state: string; reap: string; eval: string; rounds: string; drive: string };
  };
  let rows = $state<Row[]>([]);
  let groups = $state<Group[]>([]);
  let css = $state('');
  let error = $state('');
  let loaded = $state(false);
  let ms = $state<number | null>(null);
  let busy = false;

  async function load() {
    if (busy) return;
    busy = true;
    const t = performance.now();
    try {
      const r = await fetch('/api/tagger-dashboard?raw=1&part=tags&format=json', { cache: 'no-store', signal: AbortSignal.timeout(30000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      rows = d.rows ?? []; groups = d.groups ?? []; css = d.css ?? ''; error = '';
      ms = Math.round(performance.now() - t);
    } catch (e) { error = `タグ状況を読めません (${(e as Error).message})`; }
    finally { busy = false; loaded = true; }
  }
  $effect(() => {
    if (!active) return;
    untrack(() => void load());
    return poll(() => untrack(() => void load()), 120_000);
  });

  const STATES = $derived({
    of: (r: Row) => r.group,
    label: Object.fromEntries(groups.map(g => [g.key, g.label])) as Record<string, string>,
    color: Object.fromEntries(groups.map(g => [g.key, g.color])) as Record<string, string>,
    order: groups.map(g => g.key),
  });
  const COLS: Column<Row>[] = [
    { key: '__state', title: '区分', value: r => r.group },
    { key: 'tag', title: 'タグ', value: r => r.tag, cell: tagCell },
    { key: 'state', title: '次工程・配備設定', value: r => r.st.join(' '), cell: stateCell },
    { key: 'reap', title: 'reap', value: r => r.reap, num: true, cell: reapCell },
    { key: 'eval', title: '評価', value: r => r.precision ?? -1, num: true, cell: evalCell },
    { key: 'corr', title: '訂正記録', value: r => r.corrections, num: true },
    { key: 'viol', title: '不一致', value: r => r.violations, num: true, cell: violCell },
    { key: 'gt', title: 'GT 正 / 負', value: r => r.pos, num: true, cell: gtCell },
    { key: 'aadd', title: '自動増', value: r => r.auto_add, num: true },
    { key: 'arm', title: '自動減', value: r => r.auto_rm, num: true },
    { key: 'madd', title: '手動増', value: r => r.man_add, num: true },
    { key: 'mrm', title: '手動減', value: r => r.man_rm, num: true },
    { key: 'rounds', title: '補正R', value: r => r.rounds, num: true, cell: roundsCell },
    { key: 'drive', title: '次にすること', value: r => r.task?.action ?? '', cell: driveCell },
  ];
</script>

<svelte:head>{@html css ? `<style data-tagger-visual>${css}</style>` : ''}</svelte:head>

{#snippet tagCell(r: Row)}<a href={`/?q=${encodeURIComponent(r.tag)}`} target="_blank" rel="noopener noreferrer"><b>{r.tag}</b></a>{#if r.role}<div class="mut">{r.role}</div>{/if}{/snippet}
{#snippet stateCell(r: Row)}<div class="frag">{@html r.html.state}</div>{/snippet}
{#snippet reapCell(r: Row)}<div class="frag">{@html r.html.reap}</div>{/snippet}
{#snippet evalCell(r: Row)}<div class="frag">{@html r.html.eval}</div>{/snippet}
{#snippet violCell(r: Row)}{r.violations} <span class="mut">({r.unwanted_present} / {r.wanted_missing})</span>{/snippet}
{#snippet gtCell(r: Row)}{r.pos} / {r.neg}{/snippet}
{#snippet roundsCell(r: Row)}<div class="frag">{@html r.html.rounds}</div>{/snippet}
{#snippet driveCell(r: Row)}<div class="frag drive">{@html r.html.drive}</div>{/snippet}

<section class="tagger-tags" aria-labelledby="tagger-tags-title">
  <h2 id="tagger-tags-title">タグ状況 <span class="count">{rows.length} タグ{#if ms != null} · 読み込み {ms}ms{/if} · 2 分ごとに更新</span></h2>
  {#if error}<p class="err" role="alert">{error}</p>{/if}
  {#if !loaded}<p class="mut">タグ状況を読み込み中…</p>
  {:else}
    <DataTable {rows} columns={COLS} key={r => r.tag} label="タグ状況" states={STATES} initialSort="viol" initialDesc
               search={r => `${r.tag} ${r.role} ${r.group_label} ${r.st.join(' ')} ${r.task?.action ?? ''}`}
               empty="この条件のタグはありません" />
    <details class="legend"><summary>指標・構成の説明</summary>
      <p class="mut">状態: 🟢live (稼働 release に焼込) · 🧩policy 設定 · 🛡veto 設定 · 🎯reap 権限 · ⭐昇格候補 · 🔄学習依頼済 · ◔候補 · ⚠quarantine。
        <b>評価</b> = 現行版の予測と独立した固定正解の比較 (記録がなければ未測定)。<b>訂正記録</b> = 保存中の人手負例数。
        <b>不一致</b> = 人が不要としたタグが残る数 + 人が必要としたタグが無い数 (モデル精度ではない)。<b>GT 正 / 負</b> = 全 GT と未同期 pin。
        <b>自動増/減</b> = タガーの付与/削除、<b>手動増/減</b> = 人の付与/削除 (直近 7 日)。手動減が人の補正の実信号。
        <b>補正R</b> = 検証プールを反復した補正ラウンド (古→新、右へ下がれば改善)。<b>次にすること</b> = 記録から導いた次工程 (実行の主張ではない)。</p>
    </details>
  {/if}
</section>

<style>
  .tagger-tags { padding: 16px 24px 24px; }
  h2 { font-size: 15px; margin: 0 0 8px; }
  .count { font-size: 12px; color: var(--muted); font-weight: normal; }
  .err { color: #f85149; }
  .legend { margin-top: 10px; }
  .legend summary { cursor: pointer; font-size: 13px; }
  .frag { white-space: normal; }
  .drive { min-width: 13.75rem; }
  /* the server-rendered cells' classes (the tagger frame's styles, kept to what the cells use) */
  .tagger-tags :global(.mut) { opacity: .65; font-size: 12px; }
  .tagger-tags :global(.mono) { font-family: ui-monospace, monospace; }
  .tagger-tags :global(.sb) { display: inline-block; margin-right: 3px; }
  .tagger-tags :global(.perf-bad) { color: #f85149; font-weight: 700; }
  .tagger-tags :global(.perf-warn) { color: #d29922; font-weight: 600; }
  .tagger-tags :global(.perf-ok) { color: #3fb950; }
  .tagger-tags :global(.perf-fp) { color: #f85149; font-weight: 600; }
  .tagger-tags :global(.promote) { color: #000; background: #ffd33d; font-weight: 700; padding: 0 5px; border-radius: 4px; }
  .tagger-tags :global(.auto-go) { display: inline-block; color: #fff; background: #1f6feb; font-weight: 600; font-size: 11px; padding: 1px 6px; border-radius: 4px; }
  .tagger-tags :global(.auto-wait) { display: inline-block; color: #8b949e; border: 1px solid #30363d; font-size: 11px; padding: 1px 6px; border-radius: 4px; }
  .tagger-tags :global(.pbar) { display: inline-block; width: 4.375rem; height: 8px; background: #30363d; border-radius: 4px; overflow: hidden; vertical-align: middle; margin-right: 6px; }
  .tagger-tags :global(.pbar-fill) { display: block; height: 100%; }
  .tagger-tags :global(.rbar-row) { display: flex; align-items: flex-end; gap: 2px; height: 28px; width: 8.75rem; }
  .tagger-tags :global(.rbar) { display: inline-block; width: .625rem; border-radius: 2px 2px 0 0; min-height: 3px; }
  .tagger-tags :global(.frag details summary) { cursor: pointer; font-size: 12px; color: var(--muted); }
  .tagger-tags :global(.frag a) { color: #58a6ff; }
  @media (max-width: 37.5em) { .tagger-tags { padding: 12px; } }
</style>
