<script lang="ts" module>
  // exported for the tables' users (a type in the instance script is not exported)
  export type Column<R> = {
    key: string;
    title: string;
    value: (row: R) => string | number | null | undefined;   // what sorts (and what shows, without `cell`)
    num?: boolean;                                              // right-aligned, sorts largest first on the first click
    cell?: Snippet<[R]>;
    hint?: string;
    sortable?: boolean;                                         // false: the header is a label, not a button
  };
  export type States<R> = {
    of: (row: R) => string;
    label: Record<string, string>;
    color: Record<string, string>;      // a CSS colour per state; the label is always shown next to it
    order?: string[];                   // legend order (and the order a state column sorts in)
  };
  /** A big list the server sorts, filters and pages (docs/notes/dashboards-unification.md (4)): the table shows the page
   *  it is given and every control calls `go`, which changes the URL; nothing is re-sorted in the browser. */
  export type ServerList = {
    sort: string | null; desc: boolean; query: string;
    total: number; offset: number; limit: number;
    counts?: Record<string, number>;    // the state legend's counts over the whole list (the server's facets)
    state?: string | null;              // the state filter in force
    go: (change: { sort?: string; desc?: boolean; query?: string; offset?: number; state?: string | null }) => void;
  };
</script>

<script lang="ts" generics="T">
  // The dashboards' one table (owner 2026-12-03, every dashboard: 「一覧はちゃんとテーブルにしてフィルタリングやソートも
  // できるように」「変に領域を指定するのやめて」): full width, every column sortable from its header (aria-sort), a text
  // filter, and — when rows have a state — a legend that counts the states, shows each as its colour with its label, and
  // filters by it. Cells render as text by default; a column's `cell` snippet renders anything else.
  import type { Snippet } from 'svelte';

  let {
    rows, columns, key, label, states = null, search = null, initialSort = null, initialDesc = false,
    rowClass = null, empty = 'この条件の行はありません', tools = null, after = null, expanded = null, server = null,
  }: {
    rows: T[];
    columns: Column<T>[];
    key: (row: T) => string | number;
    label: string;                                  // the table's accessible name
    states?: States<T> | null;
    search?: ((row: T) => string) | null;           // the text the filter looks in; null hides the filter
    initialSort?: string | null;
    initialDesc?: boolean;
    rowClass?: ((row: T) => string) | null;
    empty?: string;
    tools?: Snippet | null;                         // extra controls on the tool row (right side)
    after?: Snippet<[T]> | null;                    // an extra full-width row under a row (details)
    expanded?: ((row: T) => boolean) | null;        // with `after`: only these rows show it (null = every row)
    server?: ServerList | null;                     // a big list: the server sorts, filters and pages
  } = $props();

  import { keyRows } from '#lib/rowKeys.ts';

  let sortKey = $state<string | null>(initialSort);
  let sortDesc = $state(initialDesc);
  let stateFilter = $state<string | null>(null);
  let query = $state('');

  const curSort = $derived(server ? server.sort : sortKey);
  const curDesc = $derived(server ? server.desc : sortDesc);
  const curState = $derived(server ? (server.state ?? null) : stateFilter);
  function sortBy(k: string) {
    if (server) {
      const num = !!columns.find(c => c.key === k)?.num;
      server.go({ sort: k, desc: server.sort === k ? !server.desc : num, offset: 0 });
      return;
    }
    if (sortKey === k) { sortDesc = !sortDesc; return; }
    sortKey = k; sortDesc = !!columns.find(c => c.key === k)?.num;
  }
  function pickState(s: string) {
    if (server) { server.go({ state: server.state === s ? null : s, offset: 0 }); return; }
    stateFilter = stateFilter === s ? null : s;
  }
  let serverQuery = $state('');
  $effect(() => { serverQuery = server?.query ?? ''; });
  const counts = $derived.by(() => {
    if (!states) return [] as [string, number][];
    const m = new Map<string, number>();
    if (server?.counts) for (const [s, n] of Object.entries(server.counts)) { if (n > 0) m.set(s, n); }
    else for (const r of rows) { const s = states.of(r); m.set(s, (m.get(s) ?? 0) + 1); }
    const order = states.order ?? [...m.keys()].sort();
    return [...order.filter(s => m.has(s)), ...[...m.keys()].filter(s => !order.includes(s))].map(s => [s, m.get(s)!] as [string, number]);
  });
  const rank = (s: string) => { const i = states?.order?.indexOf(s) ?? -1; return i < 0 ? 999 : i; };
  const shown = $derived.by(() => {
    if (server) return rows;                       // the server already filtered, sorted and paged
    const q = query.trim().toLowerCase();
    let list = rows.filter(r => (!stateFilter || states?.of(r) === stateFilter) && (!q || !search || search(r).toLowerCase().includes(q)));
    const col = columns.find(c => c.key === sortKey);
    if (col) {
      const isState = states && col.key === '__state';
      list = [...list].sort((a, b) => {
        const x = isState ? rank(states!.of(a)) : col.value(a), y = isState ? rank(states!.of(b)) : col.value(b);
        if (x == null && y == null) return 0;
        if (x == null) return 1;
        if (y == null) return -1;
        const d = typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'ja', { numeric: true });
        return sortDesc ? -d : d;
      });
    }
    return list;
  });
  // a key two rows share no longer stops the page (#114): rows render with an occurrence suffix, and the table says so
  const keyed = $derived(keyRows(shown, key));
  const duplicateKeys = $derived(keyRows(rows, key).duplicates);
  $effect(() => {
    if (duplicateKeys.length) console.error(`DataTable「${label}」: duplicate row keys`, duplicateKeys.slice(0, 10));
  });
</script>

<div class="data-table" role="region" aria-label={label}>
  {#if duplicateKeys.length}
    <p class="dt-dup" role="alert" data-dt-duplicate-keys={duplicateKeys.length}>
      行の識別キーが重複しています ({duplicateKeys.length} 種: {duplicateKeys.slice(0, 3).join('、')}{duplicateKeys.length > 3 ? '…' : ''}) — 表示は続けますが、画面の作りの誤りです。
    </p>
  {/if}
  {#if states || search || tools || server}
    <div class="dt-tools">
      {#if states && counts.length}
        <div class="dt-bar" role="img" aria-label={counts.map(([s, n]) => `${states.label[s] ?? s} ${n}`).join('、')}>
          {#each counts as [s, n] (s)}<span class="dt-seg" style={`flex:${n};background:${states.color[s] ?? 'var(--muted)'}`}></span>{/each}
        </div>
        <div class="dt-legend" aria-label="状態で絞り込む">
          {#each counts as [s, n] (s)}
            <button type="button" class="dt-lg" class:on={curState === s} aria-pressed={curState === s}
                    style={`--c:${states.color[s] ?? 'var(--muted)'}`} onclick={() => pickState(s)}>
              <i></i>{states.label[s] ?? s} {n}
            </button>
          {/each}
        </div>
      {/if}
      {#if server}
        {#if search}<form class="dt-qf" role="search" onsubmit={(e) => { e.preventDefault(); server.go({ query: serverQuery.trim(), offset: 0 }); }}>
          <input class="dt-q" type="search" bind:value={serverQuery} placeholder="絞り込む (Enter)" aria-label={`${label}を絞り込む`} />
        </form>{/if}
        <span class="dt-count">{server.total} 件{#if server.total > rows.length} ({server.offset + 1}–{server.offset + rows.length}){/if}</span>
      {:else}
        {#if search}<input class="dt-q" type="search" bind:value={query} placeholder="絞り込む" aria-label={`${label}を絞り込む`} />{/if}
        <span class="dt-count">{shown.length === rows.length ? `${rows.length} 件` : `${shown.length} / ${rows.length} 件`}</span>
      {/if}
      {#if tools}<div class="dt-extra">{@render tools()}</div>{/if}
    </div>
  {/if}
  <div class="dt-scroll">
    <table aria-label={label}>
      <thead><tr>
        {#each columns as c (c.key)}
          <th class:num={c.num} aria-sort={curSort === c.key ? (curDesc ? 'descending' : 'ascending') : 'none'} title={c.hint}>
            {#if c.sortable === false}<span class="dt-th">{c.title}</span>
            {:else}<button type="button" onclick={() => sortBy(c.key)}>{c.title}<span class="dt-arrow" aria-hidden="true">{curSort === c.key ? (curDesc ? '▼' : '▲') : ''}</span></button>{/if}
          </th>
        {/each}
      </tr></thead>
      <tbody>
        {#each keyed.items as { row: r, key: k, renderKey } (renderKey)}
          <tr class={rowClass?.(r) ?? ''} data-key={k}>
            {#each columns as c (c.key)}
              <td class:num={c.num}>
                {#if c.cell}{@render c.cell(r)}
                {:else if c.key === '__state' && states}<span class="dt-state" style={`--c:${states.color[states.of(r)] ?? 'var(--muted)'}`}>{states.label[states.of(r)] ?? states.of(r)}</span>
                {:else}{c.value(r) ?? '—'}{/if}
              </td>
            {/each}
          </tr>
          {#if after && (!expanded || expanded(r))}<tr class="dt-after"><td colspan={columns.length}>{@render after(r)}</td></tr>{/if}
        {/each}
        {#if !shown.length}<tr><td class="dt-empty" colspan={columns.length}>{empty}</td></tr>{/if}
      </tbody>
    </table>
  </div>
  {#if server && server.total > server.limit}
    {@const pages = Math.ceil(server.total / server.limit)}
    <nav class="dt-pager" aria-label={`${label}の頁`}>
      <button type="button" disabled={server.offset === 0} onclick={() => server.go({ offset: Math.max(0, server.offset - server.limit) })}>← 前</button>
      <span>{Math.floor(server.offset / server.limit) + 1} / {pages} 頁</span>
      <button type="button" disabled={server.offset + server.limit >= server.total} onclick={() => server.go({ offset: server.offset + server.limit })}>次 →</button>
    </nav>
  {/if}
</div>

<style>
  .data-table { width: 100%; min-width: 0; }
  .dt-tools { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-bottom: 8px; }
  .dt-bar { flex: 1 1 12.5rem; min-width: 7.5rem; display: flex; gap: 2px; height: 12px; }
  .dt-seg { border-radius: 3px; }
  .dt-legend { display: flex; gap: 6px; flex-wrap: wrap; }
  .dt-lg { display: inline-flex; align-items: center; gap: 5px; font: inherit; font-size: .78rem; color: var(--text); background: transparent; border: 1px solid var(--line); border-radius: 6px; padding: 2px 8px; cursor: pointer; }
  .dt-lg i { width: .625rem; height: 10px; border-radius: 2px; background: var(--c); display: inline-block; }
  .dt-lg.on { border-color: var(--c); background: color-mix(in srgb, var(--c) 14%, transparent); }
  /* the shared control tokens (web/static/control-tokens.css), like every other input — control-density checks them */
  .dt-q { flex: 0 1 15rem; min-width: 0; box-sizing: border-box; height: var(--control-height); background: var(--input); color: var(--text); border: 1px solid var(--line); border-radius: var(--control-radius); padding: 0 var(--control-padding-x); }
  .dt-count { color: var(--muted); font-size: .8rem; margin-left: auto; white-space: nowrap; }
  .dt-extra { display: flex; gap: 8px; align-items: center; }
  .dt-scroll { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-size: .85rem; }
  th, td { padding: 6px 10px; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; }
  th { padding: 0; white-space: nowrap; position: sticky; top: 0; background: var(--surface); z-index: 1; }
  /* #289: a table wider than its box scrolls inside it, and its first column stays in view (the row's name or number) */
  th:first-child, td:first-child { position: sticky; left: 0; background: var(--surface); z-index: 1; }
  th:first-child { z-index: 2; }
  .dt-after > td:first-child { position: static; }
  th button { width: 100%; text-align: inherit; font: inherit; font-weight: 600; color: var(--muted); background: none; border: 0; padding: 7px 10px; cursor: pointer; }
  th[aria-sort="ascending"] button, th[aria-sort="descending"] button { color: var(--text); }
  .dt-th { display: block; font-weight: 600; color: var(--muted); padding: 7px 10px; }
  .dt-arrow { margin-left: 4px; font-size: .75em; }
  .num, th.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  th.num button { text-align: right; }
  tbody tr:hover:not(.dt-after) { background: #ffffff08; }
  .dt-state { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
  .dt-state::before { content: ''; width: .5625rem; height: 9px; border-radius: 2px; background: var(--c); }
  .dt-after > td { padding: 2px 6px 10px; }
  .dt-empty { color: var(--muted); text-align: center; padding: 1.5rem; }
  .dt-qf { display: contents; }
  .dt-pager { display: flex; justify-content: center; align-items: center; gap: 12px; padding: 10px 0; font-size: .85rem; }
  .dt-pager button { font: inherit; color: var(--text); background: transparent; border: 1px solid var(--line); border-radius: 6px; padding: 3px 12px; cursor: pointer; }
  .dt-pager button:disabled { opacity: .4; cursor: default; }
  .dt-dup { margin: 0 0 6px; padding: 4px 8px; border: 1px solid #da3633; border-radius: 4px; color: #f85149; font-size: .82rem; }
</style>
