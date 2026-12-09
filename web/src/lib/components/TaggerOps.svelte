<script lang="ts" module>
  import { poll } from '#lib/poll.ts';
  // one read for the three categories (the frame computes them together)
  let shared: { at: number; doc: Promise<any> } | null = null;
  function read(force = false): Promise<any> {
    if (!force && shared && Date.now() - shared.at < 30_000) return shared.doc;
    const doc = fetch('/api/tagger-dashboard?raw=1&part=frame&include_nodes=false&format=json', { cache: 'no-store', signal: AbortSignal.timeout(30000) })
      .then(r => { if (!r.ok) throw new Error(`HTTP ${r.status}`); return r.json(); });
    shared = { at: Date.now(), doc };
    doc.catch(() => { shared = null; });
    return doc;
  }
</script>

<script lang="ts">
  // 自動化・保留中・処理実績 on the dashboards' build (#94 step 3): what the tagger frame showed as server HTML, now
  // tiles and DataTables from /api/tagger-dashboard?part=frame&format=json (the same values the frame was built from).
  import { untrack } from 'svelte';
  import DataTable, { type Column } from '#lib/components/DataTable.svelte';

  let { section, active = true }: { section: 'automation' | 'held' | 'activity' | 'settings'; active?: boolean } = $props();
  type Held = { tag: string; reason_class: string; reason: string; auto_release: boolean; p_deploy: string | null;
                gt_hold: [number, number]; gt_now: [number, number]; grew: boolean; measurements: number; reject: string };
  type Act = { actor_id: string; host: string | null; release_id: number | null; n24h: number; n7d: number;
               added_7d: number; removed_7d: number; last_seen: string | null; i: number };
  type Setting = { key: string; value: number | string; description: string | null; updated_at: string | null; updated_by: string | null };
  let doc = $state<any>(null);
  // an actor reports from several hosts and releases: rows are keyed by position, not by any one field
  const actRows = $derived<Act[]>((doc?.activity ?? []).map((a: Act, i: number) => ({ ...a, i })));
  let draft = $state<Record<string, string>>({});
  let saving = $state<Record<string, 'saving' | 'saved' | string | undefined>>({});
  async function save(c: Setting) {
    const v = (draft[c.key] ?? String(c.value)).trim();
    if (v === '' || !Number.isFinite(Number(v))) { saving[c.key] = '数値を入れてください'; return; }
    saving[c.key] = 'saving';
    try {
      const r = await fetch('/api/tagger-config', { method: 'POST', headers: { Accept: 'application/json' },
                                                    body: new URLSearchParams({ key: c.key, value: v }) });
      if (!r.ok) throw new Error(`HTTP ${r.status} ${(await r.text()).slice(0, 120)}`);
      saving[c.key] = 'saved'; draft[c.key] = undefined as unknown as string;
      await load(true);
    } catch (e) { saving[c.key] = `保存できません (${(e as Error).message})`; }
  }
  const SET_COLS: Column<Setting>[] = [
    { key: 'key', title: '設定', value: c => c.key, cell: setKeyCell },
    { key: 'desc', title: '説明', value: c => c.description ?? '', cell: setDescCell },
    { key: 'value', title: '値', value: c => Number(c.value), num: true, cell: setValueCell },
    { key: 'updated', title: '更新', value: c => c.updated_at ?? '', cell: setUpdatedCell },
  ];
  let error = $state('');

  async function load(force = false) {
    try { doc = await read(force); error = ''; }
    catch (e) { error = `読めません (${(e as Error).message})`; }
  }
  $effect(() => {
    if (!active) return;
    untrack(() => void load());
    return poll(() => untrack(() => void load(true)));
  });

  const n = (v: number | null | undefined) => (v == null ? '—' : v.toLocaleString());
  const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : '—');

  const HELD_STATES = {
    of: (h: Held) => (h.grew ? 'grew' : h.auto_release ? 'auto' : 'human'),
    label: { grew: 'GT が伸びた — 自動 release 対象', auto: 'GT が伸びれば自動 release', human: '人の release/dismiss 待ち' },
    color: { grew: '#2ea043', auto: '#d29922', human: '#da3633' },
    order: ['human', 'grew', 'auto'],
  };
  const HELD_COLS: Column<Held>[] = [
    { key: '__state', title: '解け方', value: h => (h.grew ? 'grew' : h.auto_release ? 'auto' : 'human') },
    { key: 'tag', title: 'タグ', value: h => h.tag, cell: heldTagCell },
    { key: 'reason', title: '理由', value: h => h.reason },
    { key: 'pdep', title: 'P_deploy', value: h => (h.p_deploy == null ? -1 : Number(h.p_deploy)), num: true, cell: pdepCell },
    { key: 'gt', title: 'GT hold → 現在 (正/負)', value: h => h.gt_now[0], num: true, cell: gtCell },
    { key: 'meas', title: '測定', value: h => h.measurements, num: true },
    { key: 'reject', title: '却下の根拠', value: h => h.reject, cell: rejectCell },
  ];
  const ACT_COLS: Column<Act>[] = [
    { key: 'actor', title: 'actor', value: a => a.actor_id, cell: actorCell },
    { key: 'host', title: 'host', value: a => a.host ?? '' , cell: hostCell },
    { key: 'rel', title: 'release', value: a => a.release_id ?? -1, num: true, cell: relCell },
    { key: 'n24', title: '24 時間', value: a => a.n24h, num: true },
    { key: 'n7', title: '7 日', value: a => a.n7d, num: true },
    { key: 'add', title: '付与 (7 日)', value: a => a.added_7d, num: true },
    { key: 'rm', title: '削除 (7 日)', value: a => a.removed_7d, num: true },
    { key: 'last', title: '最後', value: a => a.last_seen ?? '', cell: lastCell },
  ];
</script>

{#snippet heldTagCell(h: Held)}<a href={`/?q=${encodeURIComponent(h.tag)}`} target="_blank" rel="noopener noreferrer"><b>{h.tag}</b></a>{/snippet}
{#snippet pdepCell(h: Held)}{h.p_deploy ?? '—'}{/snippet}
{#snippet gtCell(h: Held)}{h.gt_hold[0]}/{h.gt_hold[1]} → <b>{h.gt_now[0]}/{h.gt_now[1]}</b>{/snippet}
{#snippet rejectCell(h: Held)}<span class="mut wrap">{h.reject || '—'}</span>{/snippet}
{#snippet actorCell(a: Act)}<code>{a.actor_id.slice(0, 48)}</code>{/snippet}
{#snippet hostCell(a: Act)}{a.host ?? '(host 未報告)'}{/snippet}
{#snippet relCell(a: Act)}{a.release_id ?? '—'}{/snippet}
{#snippet lastCell(a: Act)}{when(a.last_seen)}{/snippet}
{#snippet setKeyCell(c: Setting)}<code>{c.key}</code>{/snippet}
{#snippet setDescCell(c: Setting)}<span class="mut wrap">{c.description ?? ''}</span>{/snippet}
{#snippet setValueCell(c: Setting)}
  <form class="setform" onsubmit={(e) => { e.preventDefault(); void save(c); }}>
    <input type="number" step="any" aria-label={`${c.key} の値`} value={draft[c.key] ?? String(c.value)}
           oninput={(e) => draft[c.key] = (e.currentTarget as HTMLInputElement).value} />
    <button type="submit" disabled={saving[c.key] === 'saving'}>{saving[c.key] === 'saving' ? '保存中…' : '更新'}</button>
  </form>
  {#if saving[c.key] === 'saved'}<div class="ok">保存しました</div>{:else if saving[c.key] && saving[c.key] !== 'saving'}<div class="err">{saving[c.key]}</div>{/if}
{/snippet}
{#snippet setUpdatedCell(c: Setting)}{when(c.updated_at)}<div class="mut">{c.updated_by ?? ''}</div>{/snippet}

<section class="ops">
  {#if error}<p class="err" role="alert">{error}</p>{/if}
  {#if !doc}{#if !error}<p class="mut">読み込み中…</p>{/if}
  {:else if section === 'automation'}
    {@const a = doc.automation}
    <h2>自動化の稼働状況 <span class="count">sweep の継続再タグと証拠ゲートの reap</span></h2>
    <div class="tiles">
      <div class="tile"><b>{a.sweep_pct.toFixed(1)}%</b><span>backlog 再タグ済 (rel {a.release_id})</span></div>
      <div class="tile"><b>{n(a.remaining)}</b><span>残り backlog</span></div>
      <div class="tile"><b>{n(a.pending)}</b><span>いま pending (worker の処理待ち)</span></div>
      <div class="tile"><b>{n(a.done_1h)}</b><span>完了 / 1 時間 · reap {n(a.reap_1h)}</span></div>
      <div class="tile"><b>{n(a.done_24h)}</b><span>完了 / 24 時間 · reap {n(a.reap_24h)}</span></div>
      <div class="tile"><b>{a.character.pct.toFixed(1)}%</b><span>キャラ付き post ({n(a.character.covered)} / {n(a.character.total)})</span></div>
    </div>
    <div class="bar" title={`${n(a.processed)} / ${n(a.total)} 処理済`}><i style:width={`${Math.min(100, a.sweep_pct)}%`}></i></div>
    <p class="mut">{n(a.processed)} / {n(a.total)} 処理済。再タグは既存タグの作り直しなので『付与』はほぼ増えない — 稼働の実信号は完了数と reap (自動の削除)。</p>
    <h3>reap 権限のあるタグ <span class="count">recall ≥ {Math.round(a.reap_min * 100)}% · 24 時間で減っていくのが進み</span></h3>
    {#if a.reap_tags.length}
      <table class="plain"><thead><tr><th>タグ</th><th class="r">いまの数</th><th class="r">24 時間の削除</th></tr></thead>
        <tbody>{#each a.reap_tags as r (r.tag)}<tr><td>{r.tag}</td><td class="r">{n(r.current)}</td><td class="r fp">−{n(r.reaped_24h)}</td></tr>{/each}</tbody></table>
    {:else}<p class="mut">reap 権限のあるタグはありません。</p>{/if}
    <h3>character 判定 <span class="count">24 時間の付与 host 別 · pixai が動いている host</span></h3>
    <p>{#each a.character.applied_24h as c (c.host)}<span class="pill">{c.host} {n(Number(c.n))}</span>{:else}<span class="mut">24 時間の付与なし</span>{/each}</p>
    <p>{#each a.character.pixai_hosts as h (h.host)}<span class="pill" class:bad={!h.has_pixai}>{h.has_pixai ? '稼働' : 'pixai なし'} {h.host}</span>{:else}<span class="mut">6 時間以内の completion なし</span>{/each}</p>
  {:else if section === 'held'}
    <h2>保留中 (held) <span class="count">{doc.held.length} タグ — reconciler が自動で held にした候補</span></h2>
    <DataTable rows={doc.held} columns={HELD_COLS} key={h => h.tag} label="held の候補" states={HELD_STATES} initialSort="__state"
               search={h => `${h.tag} ${h.reason} ${h.reject}`} empty="いま held の候補はありません" />
    <p class="mut">自動 release は GT で解ける理由 (prevalence ceiling・GT 不足) だけ。vocab 欠落・serving 不到達などは GT が増えても戻らず、人の release / dismiss 待ち。</p>
  {:else if section === 'settings'}
    <h2>閾値設定 <span class="count">tagger_config — 学習と自動判定に使う値。変更は誰がしたかと一緒に記録される</span></h2>
    <DataTable rows={doc.settings ?? []} columns={SET_COLS} key={c => c.key} label="タガーの閾値設定" initialSort="key"
               search={c => `${c.key} ${c.description ?? ''}`} empty="tagger_config がありません" />
  {:else}
    <h2>処理実績 <span class="count">post_tag_audit の actor 単位 · 直近 7 日に 1 件以上</span></h2>
    <DataTable rows={actRows} columns={ACT_COLS} key={a => a.i} label="タガーの処理実績" initialSort="n24" initialDesc
               search={a => `${a.actor_id} ${a.host ?? ''}`} empty="直近 7 日の自動タグの監査行はありません" />
  {/if}
</section>

<style>
  .ops { padding: 16px 24px 24px; }
  h2 { font-size: 15px; margin: 0 0 10px; }
  h3 { font-size: 13px; margin: 18px 0 6px; }
  .count { font-size: 12px; color: var(--muted); font-weight: normal; }
  .err { color: #f85149; }
  .mut { color: var(--muted); font-size: 12px; }
  .wrap { white-space: normal; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(11.875rem, 1fr)); gap: 8px; }
  .tile { border: 1px solid var(--line); border-radius: 6px; padding: 8px 10px; font-size: 12px; color: var(--muted); }
  .tile b { display: block; font-size: 20px; color: var(--text); }
  .bar { height: 8px; background: #30363d; border-radius: 4px; overflow: hidden; margin: 10px 0 4px; max-width: 30rem; }
  .bar i { display: block; height: 100%; background: #2ea043; }
  .plain { border-collapse: collapse; font-size: 13px; }
  .plain th, .plain td { padding: 3px 12px 3px 0; border-bottom: 1px solid var(--line); text-align: left; }
  .plain .r { text-align: right; }
  .fp { color: #f85149; }
  .pill { display: inline-block; border: 1px solid var(--line); border-radius: 4px; padding: 0 6px; margin: 0 4px 4px 0; font-size: 12px; }
  .pill.bad { border-color: #da3633; }
  .setform { display: inline-flex; gap: 4px; justify-content: flex-end; }
  .setform input { width: 6.875rem; text-align: right; }
  .ok { color: #3fb950; font-size: 12px; }
  @media (max-width: 37.5em) { .ops { padding: 12px; } }
</style>
