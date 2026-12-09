<script lang="ts">
  import { poll } from '#lib/poll.ts';
  // Kura's task table (owner 2026-12-05 『タスクは客観的な場所に積まれているか。頭の中だけになっていないか』).
  // Every request an agent takes is a row here; the agent keeps its state with scripts/kura_task.py (or PATCH
  // /api/tasks/{id}). Dashboard policy (owner 12-03): full width, one DataTable with sort and filters, colour only
  // for state and always with its label.
  import { untrack } from 'svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';
  import Header from '#lib/components/Header.svelte';
  import DashboardNav from '#lib/components/DashboardNav.svelte';

  type Task = {
    id: number; area: string; title: string; owner: string; state: string; requested_by: string; note: string;
    cause: string | null; fixes_cause: string | null;
    created_at: string; updated_at: string; done_at: string | null;
  };
  type Cause = { key: string; label: string; count: number; fixes: { id: number; state: string }[] };
  type Event = { id: number; at: string; actor: string; via: string; kind: string; change: Record<string, string> };
  let tasks = $state<Task[]>([]);
  let causes = $state<Cause[]>([]);
  let serverNow = $state<string | null>(null);
  let error = $state('');
  let loaded = $state(false);
  let showDone = $state(false);
  let history = $state<Record<number, Event[] | 'loading' | undefined>>({});

  const STATE: Record<string, string> = {
    owner_waiting: 'owner待ち', requested: '依頼', working: '作業中', testing: '試験中', waiting: '待ち', done: '済',
  };
  const COLOR: Record<string, string> = {
    owner_waiting: '#da3633', requested: '#a371f7', working: '#1f6feb', testing: '#d29922', waiting: '#8b949e',
    done: '#2ea043',
  };

  async function load() {
    try {
      const r = await fetch('/api/tasks', { cache: 'no-store', signal: AbortSignal.timeout(15000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      tasks = d.tasks; causes = d.causes ?? []; serverNow = d.server_now; error = '';
    } catch (e) { error = `タスク表を読めません (${(e as Error).message})`; }
    finally { loaded = true; }
  }
  $effect(() => {
    untrack(() => void load());
    return poll(() => untrack(() => void load()));
  });

  async function toggleHistory(t: Task) {
    if (history[t.id]) { history[t.id] = undefined; return; }
    history[t.id] = 'loading';
    try {
      const r = await fetch(`/api/tasks/${t.id}`, { cache: 'no-store' });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      history[t.id] = (await r.json()).events;
    } catch { history[t.id] = []; }
  }

  const now = $derived(serverNow ? Date.parse(serverNow) : Date.now());
  const hm = (iso: string | null) => {
    if (!iso) return '—';
    const d = new Date(iso), p = (n: number) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  const ago = (iso: string) => {
    const m = Math.max(0, Math.round((now - Date.parse(iso)) / 60000));
    return m < 60 ? `${m} 分前` : m < 2880 ? `${Math.floor(m / 60)} 時間前` : `${Math.round(m / 1440)} 日前`;
  };
  // owner の依頼で担当未振り分け (kuralead 12-05、owner『仕組みで解決しろ』): scripts/owner_capture.py が owner の発言を
  // area=owner・owner=kuralead・state=requested・requested_by=owner で積む。kuralead が担当へ振る (owner を付け替える) か
  // 着手すると外れる。赤で、件数と一番古い物の経過時間を上に。
  const unassigned = (t: Task) => t.requested_by === 'owner' && t.owner === 'kuralead' && t.state === 'requested';
  const waiting = $derived(tasks.filter(unassigned).sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at)));
  let onlyUnassigned = $state(false);
  const rows = $derived(onlyUnassigned ? waiting : showDone ? tasks : tasks.filter(t => t.state !== 'done'));
  const doneCount = $derived(tasks.filter(t => t.state === 'done').length);
  const describe = (c: Record<string, string>) =>
    Object.entries(c).map(([k, v]) => k === 'state' ? `状態 → ${STATE[v] ?? v}`
      : k === 'cause' ? `原因の型 → ${v ? causeLabel[v] ?? v : 'なし'}`
      : k === 'fixes_cause' ? `直す型 → ${v ? causeLabel[v] ?? v : 'なし'}` : `${k}: ${v}`).join('、');

  const causeLabel = $derived(Object.fromEntries(causes.map(c => [c.key, c.label])) as Record<string, string>);
  // kuralead 12-05: a type that appears twice wants a task that fixes the mechanism behind it.
  const unfixed = (c: Cause) => c.count >= 2 && !c.fixes.length;
  const shownCauses = $derived([...causes].filter(c => c.count || c.fixes.length)
    .sort((a, b) => Number(unfixed(b)) - Number(unfixed(a)) || b.count - a.count));

  const STATES = {
    of: (t: Task) => t.state, label: STATE, color: COLOR, order: Object.keys(STATE),
  };
  const COLS: Column<Task>[] = [
    { key: 'id', title: '#', value: t => t.id, num: true },
    { key: '__state', title: '状態', value: t => t.state },
    { key: 'area', title: '分野', value: t => t.area },
    { key: 'cause', title: '原因の型', value: t => (t.cause ? causeLabel[t.cause] ?? t.cause : ''), cell: causeCell },
    { key: 'title', title: 'タスク', value: t => t.title, cell: titleCell },
    { key: 'owner', title: '担当', value: t => t.owner },
    { key: 'requested_by', title: '依頼元', value: t => t.requested_by },
    { key: 'updated', title: '更新', value: t => t.updated_at, cell: updatedCell },
    { key: 'created', title: '登録', value: t => t.created_at, cell: createdCell },
  ];
</script>

<svelte:head><title>タスク表 — Kura</title></svelte:head>

{#snippet titleCell(t: Task)}
  {#if unassigned(t)}<span class="unassigned-badge">担当未振り分け</span>{/if}
  <div class="title">{t.title}</div>
  {#if t.note}<div class="note">{t.note}</div>{/if}
  {#if history[t.id] === 'loading'}<div class="sub">履歴を読み込み中…</div>
  {:else if Array.isArray(history[t.id])}
    <ol class="events">
      {#each history[t.id] as Event[] as e (e.id)}
        <li><span class="sub">{hm(e.at)}</span> <b>{e.actor}</b>{e.via === 'machine_key' ? ' (機械用キー)' : ''}
          {e.kind === 'add' ? '登録' : describe(e.change)}</li>
      {/each}
    </ol>
  {/if}
{/snippet}
{#snippet updatedCell(t: Task)}
  <span title={t.updated_at}>{ago(t.updated_at)}</span>{#if t.done_at}<div class="sub">済 {hm(t.done_at)}</div>{/if}
  <div><button class="hist" onclick={() => toggleHistory(t)} aria-expanded={!!history[t.id]}>
    {history[t.id] ? '履歴を閉じる' : '履歴'}</button></div>
{/snippet}
{#snippet causeCell(t: Task)}
  {#if t.cause}<span>{causeLabel[t.cause] ?? t.cause}</span>{/if}
  {#if t.fixes_cause}<div class="sub">直す型: {causeLabel[t.fixes_cause] ?? t.fixes_cause}</div>{/if}
{/snippet}
{#snippet createdCell(t: Task)}<span title={t.created_at}>{hm(t.created_at)}</span>{/snippet}
{#snippet tools()}
  <label class="done-toggle"><input type="checkbox" bind:checked={showDone} /> 済も表示 ({doneCount})</label>
{/snippet}

<Header showSearch={false} />
<DashboardNav />
<main class="tasks">
  <h1>タスク表 <span class="count">{rows.length} 件</span></h1>
  <p class="lead">依頼を受けたら表に積み、状態は担当が表で更新します (<code>scripts/kura_task.py add / set / done</code>)。</p>
  {#if error}<p class="err" role="alert">{error}</p>{/if}
  {#if loaded && !error}
    <section class="owner-queue" class:clear={!waiting.length} data-owner-unassigned={waiting.length} aria-label="owner の依頼で担当未振り分け">
      {#if waiting.length}
        <b>owner の依頼で担当未振り分け {waiting.length} 件</b>
        <span>一番古い物 #{waiting[0].id} は {ago(waiting[0].created_at).replace('前', '')} 待ち ({hm(waiting[0].created_at)} 登録)</span>
        <label class="only"><input type="checkbox" bind:checked={onlyUnassigned} /> これだけ表示</label>
      {:else}
        <b>owner の依頼はすべて担当へ振り分け済み</b>
      {/if}
    </section>
  {/if}
  {#if shownCauses.length}
    <section class="causes" aria-label="原因の型ごとの件数">
      <span class="causes-h">原因の型</span>
      {#each shownCauses as c (c.key)}
        <span class="cause" class:alarm={unfixed(c)}>
          <b>{c.label}</b> {c.count} 件
          {#if c.fixes.length}<span class="sub">— 直し {#each c.fixes as f, i (f.id)}{i ? '・' : ''}#{f.id} {STATE[f.state] ?? f.state}{/each}</span>
          {:else if unfixed(c)}<span class="warn">— 2 回目: 仕組みの直しのタスクが無い</span>{/if}
        </span>
      {/each}
    </section>
  {/if}
  {#if loaded}
    <DataTable {rows} columns={COLS} key={t => t.id} rowClass={t => unassigned(t) ? 'unassigned' : ''} label="タスク表" states={STATES} initialSort="__state"
               search={t => `${t.id} ${t.area} ${t.title} ${t.owner} ${t.requested_by} ${t.note} ${t.cause ? causeLabel[t.cause] ?? '' : ''}`} {tools}
               empty="この条件のタスクはありません" />
  {:else}<p class="sub">読み込み中…</p>{/if}
</main>

<style>
  .tasks { padding: 0 20px 24px; }
  h1 { font-size: 1.25rem; margin: 16px 0 4px; }
  .count { font-size: .85rem; color: var(--muted); font-weight: normal; }
  .lead { margin: 0 0 12px; color: var(--muted); font-size: .85rem; }
  .err { color: #f85149; }
  .title { font-weight: 600; overflow-wrap: anywhere; }
  .note { color: var(--muted); font-size: .82rem; margin-top: 2px; white-space: pre-wrap; overflow-wrap: anywhere; }   /* #289: a long file name wraps instead of widening the table */
  .sub { color: var(--muted); font-size: .8rem; }
  .done-toggle { font-size: .85rem; white-space: nowrap; }
  .hist { font-size: .78rem; background: none; border: 1px solid var(--line); color: inherit; border-radius: 4px;
          padding: 1px 8px; cursor: pointer; }
  .events { margin: 6px 0 2px; padding-left: 18px; font-size: .82rem; }
  .causes { display: flex; flex-wrap: wrap; gap: 6px 10px; align-items: baseline; margin: 0 0 10px; font-size: .85rem; }
  .causes-h { color: var(--muted); }
  .cause { border: 1px solid var(--line); border-radius: 4px; padding: 2px 8px; }
  .cause.alarm { border-color: #da3633; }
  .warn { color: #f85149; }
  .owner-queue { display: flex; flex-wrap: wrap; gap: 4px 16px; align-items: baseline; margin: 0 0 10px; padding: 8px 12px;
                 border: 1px solid #da3633; border-left-width: 4px; border-radius: 4px; background: rgba(218, 54, 51, .12); }
  .owner-queue b { color: #ff7b72; }
  .owner-queue.clear { border-color: #2ea043; background: rgba(46, 160, 67, .08); }
  .owner-queue.clear b { color: #3fb950; }
  .owner-queue .only { font-size: .85rem; margin-left: auto; }
  .tasks :global(tr.unassigned td) { background: linear-gradient(rgba(218, 54, 51, .12), rgba(218, 54, 51, .12)), var(--surface); }
  .tasks :global(tr.unassigned td:first-child) { box-shadow: inset 3px 0 0 #da3633; }
  .unassigned-badge { display: inline-block; font-size: .75rem; color: #ff7b72; border: 1px solid #da3633; border-radius: 4px;
                      padding: 0 6px; margin-bottom: 2px; }
  .tasks :global(td:nth-last-child(-n+2)) { white-space: nowrap; }
  @media (max-width: 30em) { .tasks { padding: 0 12px 16px; } }
</style>
