<script lang="ts">
  // The owner's age-check queue (#194, docs/notes/age-question-design.md §5): every waiting post in one place, oldest
  // question first. One at a time (keys 1/2/3, ←/→) or a grid where several get the same answer. Answers are the owner's
  // only (the API refuses anyone else); nothing here changes a tag.
  import { untrack } from 'svelte';
  import Header from '#lib/components/Header.svelte';
  import DashboardNav from '#lib/components/DashboardNav.svelte';
  import AgeCard from '#lib/components/AgeCard.svelte';
  import TagDefinition from '#lib/components/TagDefinition.svelte';
  import AgeTagPrecision from '#lib/components/AgeTagPrecision.svelte';
  import Row from '#lib/layout/Row.svelte';
  import Stack from '#lib/layout/Stack.svelte';
  import Sidebar from '#lib/layout/Sidebar.svelte';
  import Grid from '#lib/layout/Grid.svelte';
  import Scroll from '#lib/layout/Scroll.svelte';
  import { onMount } from 'svelte';
  import { BASE, answerAge, answerAgePool, getAgePoolPending, retractAgeAnswer, answerCharacterAge, withdrawCharacterQuestion, mediaUrl, type AgeAnswer, type AgePoolPending, type CharacterVerdict } from '#lib/api.ts';
  import { AGE_ANSWERS, AGE_REASON, evidenceText } from '#lib/age/labels.ts';

  type Row = { post_id: number; reasons: string[]; question_id: number; asked_at: string; asked_by: string;
               evidence: Record<string, unknown>; note: string; thumbnail_url: string;
    tags?: { name: string; description: string | null }[] };
  const PAGE = 100;
  let rows = $state<Row[]>([]);
  let total = $state(0);
  let facets = $state<Record<string, number>>({});
  let canAnswer = $state(false);
  let reason = $state<string>('');
  let mode = $state<'one' | 'grid'>('one');
  let at = $state(0);
  let picked = $state<Set<number>>(new Set());
  let error = $state('');
  let loaded = $state(false);
  let busy = $state(false);
  let done = $state(0);
  // characters (§8): the waiting ones, canon-minor evidence first (kuralead 12-05)
  type Char = { key: string; label: string; state: string; reason: string | null; question_id: number | null;
                evidence: Record<string, unknown>; asked_at: string | null; asked_by: string | null; evidence_minor: boolean };
  let view = $state<'posts' | 'chars'>('posts');
  let chars = $state<Char[]>([]);
  let charTotal = $state(0);
  let charFacets = $state<Record<string, number>>({});
  let charCanAnswer = $state(false);
  let charReason = $state<Record<string, string>>({});
  const VERDICTS: { value: CharacterVerdict; label: string }[] = [
    { value: 'minor', label: '未成年' }, { value: 'not_minor', label: '未成年ではない' }, { value: 'unknown', label: '分からない' },
  ];
  async function loadChars() {
    try {
      const r = await fetch(`${BASE}/api/characters?state=unrecorded&limit=200`, { cache: 'no-store', signal: AbortSignal.timeout(15000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      chars = d.rows; charTotal = d.total; charFacets = d.facets?.state ?? {}; charCanAnswer = !!d.can_answer;
    } catch (e) { error = `キャラの年齢の列を読めません (${(e as Error).message})`; }
  }
  $effect(() => { untrack(() => void loadChars()); });
  // #334: a tag that is not a character at all (multiple_views, orc_original) — the owner withdraws its question
  async function notACharacter(c: Char) {
    if (busy || !charCanAnswer || !c.question_id) return;
    busy = true; error = '';
    try {
      await withdrawCharacterQuestion(c.question_id, (charReason[c.key] ?? '').trim() || 'キャラでない (owner)');
      chars = chars.filter(x => x.key !== c.key); charTotal = Math.max(0, charTotal - 1); done++;
    } catch (e) { error = (e as Error).message; }
    finally { busy = false; }
  }
  async function answerChar(c: Char, v: CharacterVerdict) {
    if (busy || !charCanAnswer) return;
    busy = true; error = '';
    try {
      await answerCharacterAge(c.key, v, charReason[c.key] ?? '', c.question_id);
      chars = chars.filter(x => x.key !== c.key); charTotal = Math.max(0, charTotal - 1); done++;
    } catch (e) { error = (e as Error).message; }
    finally { busy = false; }
  }
  function charEvidence(ev: Record<string, unknown>): string {
    const parts: string[] = [];
    for (const k of ['reason', 'canon', 'source', 'note']) if (typeof ev[k] === 'string') parts.push(String(ev[k]));
    if (ev.minor_line) parts.push('wildcard に # minor 行');
    if (ev.kind === 'automatic_guess') parts.push('(自動判定 — 推定)');
    return parts.join(' · ');
  }

  async function load() {
    try {
      const q = new URLSearchParams({ limit: String(PAGE) });
      if (reason) q.set('reason', reason);
      const r = await fetch(`${BASE}/api/age/queue?${q}`, { cache: 'no-store', signal: AbortSignal.timeout(15000) });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      rows = d.rows; total = d.total; facets = d.facets?.reason ?? {}; canAnswer = !!d.can_answer; error = '';
      at = Math.min(at, Math.max(0, rows.length - 1));
    } catch (e) { error = `年齢の確認の列を読めません (${(e as Error).message})`; }
    finally { loaded = true; }
  }
  $effect(() => { void reason; untrack(() => { at = 0; picked = new Set(); void load(); }); });

  const cur = $derived(rows[at] ?? null);
  // a phone answers on one card filling the screen (AgeCard); the page with its filters is one tap away
  let phone = $state(false);
  let cardOpen = $state(true);
  onMount(() => {
    const mq = matchMedia('(max-width: 56.25em)');
    const set = () => (phone = mq.matches); set();
    mq.addEventListener('change', set);
    // pool 画面からの直行 (?pool=N): id を覚えていなくても、件数とサムネイルをそのまま出す (owner 2026-12-10)
    const fromPool = new URLSearchParams(location.search).get('pool');
    if (fromPool && /^[1-9][0-9]*$/.test(fromPool)) { poolIdText = fromPool; void loadPool(); }
    return () => mq.removeEventListener('change', set);
  });
  const card = $derived(phone && cardOpen && view === 'posts' && mode === 'one' && canAnswer && cur ? cur : null);

  async function answerOne(value: AgeAnswer) {
    if (!cur || busy || !canAnswer) return;
    busy = true; error = '';
    try {
      const d = await answerAge(cur.post_id, value, cur.question_id);
      remember(cur, at, d?.answers?.[0]?.id ?? null);
      const f = { ...facets };
      for (const k of cur.reasons) if (f[k]) f[k] -= 1;
      facets = Object.fromEntries(Object.entries(f).filter(([, n]) => n > 0));
      rows = rows.filter(r => r.post_id !== cur.post_id); total = Math.max(0, total - 1); done++;
      at = Math.min(at, Math.max(0, rows.length - 1));
      if (rows.length < 10 && total > rows.length) void load();
    } catch (e) { error = (e as Error).message; }
    finally { busy = false; }
  }
  // 取り消し (owner 12-06): for 10 s the last answer can be taken back (0269: the post is pending again) and its card
  // comes back to be answered again
  let last = $state<{ row: Row; at: number; answerId: number | null } | null>(null);
  let lastTimer: ReturnType<typeof setTimeout> | undefined;
  function remember(row: Row, i: number, answerId: number | null) {
    last = { row, at: i, answerId }; clearTimeout(lastTimer); lastTimer = setTimeout(() => (last = null), 10_000);
  }
  async function undo() {
    if (!last || busy) return;
    const { row, at: i, answerId } = last; last = null; clearTimeout(lastTimer);
    // take the answer back (pending again); if that is refused the card still comes back and a new answer corrects it
    if (answerId) { try { await retractAgeAnswer(answerId); } catch (e) { error = `取り消しは記録できず — 答え直すと訂正になります (${(e as Error).message})`; } }
    const k = Math.min(i, rows.length);
    rows = [...rows.slice(0, k), row, ...rows.slice(k)]; at = k; total += 1; done = Math.max(0, done - 1);
    const f = { ...facets }; for (const r of row.reasons) f[r] = (f[r] ?? 0) + 1; facets = f;
  }
  async function answerPicked(value: AgeAnswer) {
    if (!picked.size || busy || !canAnswer) return;
    busy = true; error = '';
    const ids = rows.filter(r => picked.has(r.post_id));
    const failed: string[] = [];
    for (const r of ids) {
      try { await answerAge(r.post_id, value, r.question_id); done++; }
      catch (e) { failed.push(`#${r.post_id}: ${(e as Error).message}`); }
    }
    picked = new Set();
    if (failed.length) error = failed.join(' / ');
    busy = false;
    await load();
  }
  // pool まとめて確認 (owner 2026-12-10: デフォルメや画風を1枚ずつ見ると子供と混同しやすい — pool を並べて見てまとめて答える)
  let poolIdText = $state('');
  let poolPending = $state<AgePoolPending | null>(null);
  let poolBusy = $state(false);
  let poolNote = $state('');
  let poolResult = $state('');
  async function loadPool() {
    const id = Number(poolIdText);
    if (!Number.isInteger(id) || id <= 0 || poolBusy) return;
    poolBusy = true; error = ''; poolResult = '';
    try { poolPending = await getAgePoolPending(id); }
    catch (e) { poolPending = null; error = `pool ${id} を読めません (${(e as Error).message})`; }
    finally { poolBusy = false; }
  }
  async function confirmPoolBulk(value: AgeAnswer) {
    const p = poolPending;
    if (!p || poolBusy || !canAnswer) return;
    const label = AGE_ANSWERS.find(a => a.value === value)?.label ?? value;
    if (!window.confirm(`pool ${p.pool_id} の未回答 ${p.answerable_ids.length} 件を「${label}」としてまとめて記録します。よろしいですか？`)) return;
    poolBusy = true; error = ''; poolResult = '';
    try {
      const d = await answerAgePool(p.pool_id, value, poolNote.trim());
      poolResult = `pool ${p.pool_id}: ${d.recorded} 件を記録しました (問いを閉じた ${d.closed_questions} 件)。直したいものは各画像の画面からできます。`;
      done += d.recorded;
      await loadPool();
    } catch (e) { error = (e as Error).message; }
    finally { poolBusy = false; }
  }
  function toggle(id: number) {
    const next = new Set(picked); if (next.has(id)) next.delete(id); else next.add(id); picked = next;
  }
  function onKeydown(e: KeyboardEvent) {
    if (view !== 'posts' || mode !== 'one' || e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement) return;
    const a = AGE_ANSWERS.find(x => x.key === e.key);
    if (a) { e.preventDefault(); void answerOne(a.value); }
    else if (e.key === 'ArrowRight') { e.preventDefault(); at = Math.min(rows.length - 1, at + 1); }
    else if (e.key === 'ArrowLeft') { e.preventDefault(); at = Math.max(0, at - 1); }
  }
  const allCount = $derived(Object.values(facets).reduce((a, b) => a + b, 0));
</script>

<svelte:window onkeydown={onKeydown} />
<Header showSearch={false} />
<DashboardNav />
<main class="age">
  {#if card}
    <AgeCard row={card} next={rows[at + 1] ?? null} src={(id) => mediaUrl(`/api/post/${id}/content`)} {total} {busy}
      onanswer={(v) => answerOne(v)} onclose={() => (cardOpen = false)} undoable={!!last} onundo={undo} />
  {/if}
  {#if phone && !cardOpen && view === 'posts' && mode === 'one' && canAnswer && cur}
    <button type="button" class="open-card" data-age-open-card onclick={() => (cardOpen = true)}>札で答える (画面いっぱい)</button>
  {/if}
  <Row class="top" gap=".5rem 1rem" align="baseline" style="margin: 1rem 0 .25rem">
    <h1>年齢の確認 <span class="count" data-age-total>{view === 'posts' ? total : charTotal} 件待ち</span></h1>

    <Row gap=".375rem" role="group" aria-label="何を答えるか">
      <button type="button" class="chip" aria-pressed={view === 'posts'} data-age-view="posts" onclick={() => (view = 'posts')}>画像 <b>{total}</b></button>
      <button type="button" class="chip" aria-pressed={view === 'chars'} data-age-view="chars" onclick={() => (view = 'chars')}>キャラ <b>{charTotal}</b></button>
    </Row>
    {#if view === 'posts'}
    <Row gap=".375rem" role="group" aria-label="理由で絞る">
      <button type="button" class="chip" aria-pressed={reason === ''} onclick={() => (reason = '')}>すべて <b>{allCount}</b></button>
      {#each Object.entries(facets).sort((a, b) => b[1] - a[1]) as [k, n] (k)}
        <button type="button" class="chip" aria-pressed={reason === k} data-age-reason={k} onclick={() => (reason = k)}>{AGE_REASON[k] ?? k} <b>{n}</b></button>
      {/each}
    </Row>
    <Row gap=".375rem" role="group" aria-label="見せ方">
      <button type="button" class="chip" aria-pressed={mode === 'one'} onclick={() => (mode = 'one')}>1 枚ずつ</button>
      <button type="button" class="chip" aria-pressed={mode === 'grid'} onclick={() => (mode = 'grid')}>格子</button>
    </Row>
    {/if}
    {#if done}<span class="done">この画面で {done} 件答えた</span>{/if}
  </Row>
  {#if view === 'posts'}
  <AgeTagPrecision />
  <p class="lead">作業者・judge が立てた問いに owner が答える所。答えは「子ども / 子どもではない / 分からない」で、タグは変えない。
    {#if !canAnswer}<b>答えられるのは owner のブラウザだけ — ここでは見るだけ。</b>{/if}</p>
  {#if !canAnswer}
    <p class="not-owner" data-age-not-owner>このブラウザは owner として認められていません (ログインしていないか、owner でない user)。
      <a class="sign-in" href="/login?next=/dashboards/age">owner としてログイン</a></p>
  {/if}
  <div class="pool-bulk" data-age-pool-section>
    <Row gap=".375rem" align="center">
      <span>pool まとめて確認:</span>
      <input type="number" min="1" placeholder="pool id" data-age-pool-id bind:value={poolIdText} style="width: 8rem" />
      <button type="button" class="chip" disabled={poolBusy || !poolIdText} onclick={() => void loadPool()}>読み込む</button>
      {#if poolPending}
        <span data-age-pool-counts>全 {poolPending.counts.members} 件 · 子どもではない {poolPending.counts.not_child} · 子ども {poolPending.counts.child} · 分からない {poolPending.counts.unknown} · 待ち {poolPending.counts.pending} · 未回答 {poolPending.counts.unanswered}</span>
        <a href={`/pool/${poolPending.pool_id}`} target="_blank" rel="noopener">pool画面で一覧を見る</a>
      {/if}
    </Row>
    {#if poolPending && poolPending.answerable_ids.length}
      <Grid as="ul" fill min="10rem" gap=".625rem" style="margin-top: .625rem">
        {#each poolPending.answerable_ids.slice(0, 240) as pid (pid)}
          <li><Stack gap=".25rem">
            <span class="cell pool-cell"><img loading="lazy" src={mediaUrl(`/api/post/${pid}/thumbnail`)} alt={`#${pid}`} /></span>
            <span class="cap"><a href={`/post/${pid}`} target="_blank" rel="noopener">#{pid}</a></span>
          </Stack></li>
        {/each}
      </Grid>
      {#if poolPending.answerable_ids.length > 240}<p class="done">…ほか {poolPending.answerable_ids.length - 240} 件 (pool画面で全件)</p>{/if}
      {#if canAnswer}
        <Row class="bulk" gap=".375rem" style="margin-top: .5rem">
          <input type="text" placeholder="理由 (任意)" maxlength="400" data-age-pool-note bind:value={poolNote} />
          {#each AGE_ANSWERS as a (a.value)}
            <button type="button" class="ans {a.value} chip small" disabled={poolBusy} data-age-pool-answer={a.value}
              onclick={() => confirmPoolBulk(a.value)}>{a.label} ({poolPending.answerable_ids.length} 件)</button>
          {/each}
        </Row>
      {/if}
    {/if}
    {#if poolResult}<p class="done" data-age-pool-result>{poolResult}</p>{/if}
  </div>
  {/if}
  {#if error}<p class="err" role="alert">{error}</p>{/if}

  {#if view === 'chars'}
    <p class="lead">キャラ単位の年齢 (原作)。作業者の調べは根拠で、答えるのは owner。未記録でも何も止めない — 私たちの教師で外すのは owner が「未成年」と答えたキャラだけ。
      {#if charFacets.minor || charFacets.not_minor}答え済み: 未成年 {charFacets.minor ?? 0}・未成年ではない {charFacets.not_minor ?? 0}・分からない {charFacets.unknown ?? 0}{/if}</p>
    {#if !chars.length}
      <p class="empty" data-char-empty>未記録のキャラはありません。</p>
    {:else}
      <Scroll label="キャラの一覧">
      <table class="chars">
        <thead><tr><th>キャラ</th><th>根拠 (作業者の調べ)</th><th>問い</th>{#if charCanAnswer}<th>owner の答え</th>{/if}</tr></thead>
        <tbody>
          {#each chars as c (c.key)}
            <tr data-char={c.key} class:canon-minor={c.evidence_minor}>
              <td><b>{c.label}</b><br /><small>{c.key}</small>
                {#if c.evidence_minor}<br /><span class="minor-badge">原作で未成年の記述</span>{/if}</td>
              <td class="ev-cell">{charEvidence(c.evidence) || '—'}</td>
              <td class="ev">{c.asked_by ?? '—'}{c.asked_at ? ` · ${c.asked_at.slice(0, 10)}` : ''}</td>
              {#if charCanAnswer}
                <td class="char-answer">
                  <input type="text" placeholder="理由 (任意)" maxlength="500" bind:value={charReason[c.key]} />
                  <Row gap=".375rem">
                    {#each VERDICTS as v (v.value)}
                      <button type="button" class="ans {v.value}" disabled={busy} data-char-answer={v.value}
                        onclick={() => answerChar(c, v.value)}>{v.label}</button>
                    {/each}
                  </Row>
                  {#if c.question_id}
                    <button type="button" class="not-char" disabled={busy} data-char-withdraw={c.question_id}
                      onclick={() => notACharacter(c)}>キャラでない — 取り下げ</button>
                  {/if}
                </td>
              {/if}
            </tr>
          {/each}
        </tbody>
      </table>
      </Scroll>
    {/if}
  {:else if loaded && !rows.length && !error}
    <p class="empty" data-age-empty>待ちはありません。</p>
  {:else if mode === 'one' && cur}
    <Sidebar as="section" side="25rem" contentMin="40%" gap="1.25rem" data-age-one={cur.post_id}>
      <a class="big" href={`/post/${cur.post_id}`} target="_blank" rel="noopener">
        <img src={mediaUrl(`/api/post/${cur.post_id}/content`)} alt={`#${cur.post_id}`} />
      </a>
      {#snippet aside()}
      <aside class="side"><Stack gap=".5rem">
        {#each cur.tags ?? [] as t (t.name)}<TagDefinition name={t.name} description={t.description} />{/each}
        <p class="pos">{at + 1} / {rows.length}{total > rows.length ? ` (全 ${total})` : ''} · <a href={`/post/${cur.post_id}`}>#{cur.post_id}</a></p>
        <ul class="why">
          {#each cur.reasons as r (r)}<li>{AGE_REASON[r] ?? r}</li>{/each}
        </ul>
        {#if evidenceText(cur.reasons[0] ?? '', cur.evidence)}<p class="ev">根拠: {evidenceText(cur.reasons[0] ?? '', cur.evidence)}</p>{/if}
        {#if cur.note}<p class="ev">{cur.note}</p>{/if}
        <p class="ev">{cur.asked_by} · {cur.asked_at.slice(0, 16).replace('T', ' ')}</p>
        {#if canAnswer && !card}
          <!-- on a phone this is a bar fixed at the bottom of the screen: the reason in a line or two, then the answers
               within the thumb's reach (owner 12-06: no scrolling down to reach them); the details stay above -->
          <div class="answer-bar" data-age-answer-bar>
            <p class="bar-why">{cur.reasons.map(r => AGE_REASON[r] ?? r).join('・')}{#if evidenceText(cur.reasons[0] ?? '', cur.evidence)}{' — '}{evidenceText(cur.reasons[0] ?? '', cur.evidence)}{/if}</p>
            <div class="answers">
              {#each AGE_ANSWERS as a (a.value)}
                <button type="button" class="ans {a.value}" disabled={busy} data-age-answer={a.value}
                  onclick={() => answerOne(a.value)}><kbd>{a.key}</kbd> {a.label}</button>
              {/each}
            </div>
          </div>
        {/if}
        <Row gap=".375rem">
          <button type="button" class="chip" disabled={at === 0} onclick={() => (at = Math.max(0, at - 1))}>← 前</button>
          <button type="button" class="chip" disabled={at >= rows.length - 1} onclick={() => (at = Math.min(rows.length - 1, at + 1))}>次 →</button>
        </Row>
      </Stack></aside>
      {/snippet}
    </Sidebar>
  {:else if mode === 'grid'}
    {#if canAnswer}
      <Row class="bulk" gap=".375rem" style="margin: 0 0 .625rem">
        <span>{picked.size} 枚を選択</span>
        {#each AGE_ANSWERS as a (a.value)}
          <button type="button" class="ans {a.value} chip small" disabled={busy || !picked.size} onclick={() => answerPicked(a.value)}>{a.label}</button>
        {/each}
        <button type="button" class="chip" onclick={() => (picked = new Set(rows.map(r => r.post_id)))}>全部選ぶ</button>
        <button type="button" class="chip" disabled={!picked.size} onclick={() => (picked = new Set())}>選択を外す</button>
      </Row>
    {/if}
    <Grid as="ul" fill min="10rem" gap=".625rem">
      {#each rows as r, i (r.post_id)}
        <li class:picked={picked.has(r.post_id)}><Stack gap=".25rem">
          <button type="button" class="cell" aria-pressed={picked.has(r.post_id)} data-age-cell={r.post_id}
            onclick={() => (canAnswer ? toggle(r.post_id) : ((at = i), (mode = 'one')))}>
            <img loading="lazy" src={mediaUrl(r.thumbnail_url)} alt={`#${r.post_id}`} />
          </button>
          <span class="cap"><a href={`/post/${r.post_id}`}>#{r.post_id}</a> {r.reasons.map(x => AGE_REASON[x] ?? x).join('・')}</span>
        </Stack></li>
      {/each}
    </Grid>
  {/if}
</main>

<style>
  .age { padding: 0 20px 24px; }
  h1 { font-size: 1.25rem; margin: 0; }
  .count { font-size: .85rem; color: var(--muted); font-weight: normal; }
  .answer-bar .answers { display: flex; flex-wrap: wrap; gap: .375rem; align-items: center; }   /* debt: the phone bar → Layer */
  .chip { font-size: .85rem; padding: 3px 10px; border-radius: 6px;
    border: 1px solid var(--line); background: var(--surface); color: var(--text); cursor: pointer; }
  button[aria-pressed='true'] { border-color: var(--accent); background: var(--accent-soft); }
  .done { color: var(--muted); font-size: .85rem; }
  .lead { margin: 4px 0 12px; color: var(--muted); font-size: .85rem; }
  .err { color: #f85149; }
  .empty { color: var(--muted); padding: 40px 0; text-align: center; }
  .big { display: flex; justify-content: center; background: var(--surface); border-radius: var(--radius, 8px); min-height: 50vh; }
  .big img { max-width: 100%; max-height: calc(100vh - 200px); object-fit: contain; }
  .side { position: sticky; top: .75rem; }   /* debt: sticky → a part */
  .pos { margin: 0; font-size: .9rem; }
  .why { margin: 0; padding-left: 18px; font-weight: 600; }
  .ev { margin: 0; color: var(--muted); font-size: .82rem; }
  .ans { flex: 1; min-width: 5.625rem; white-space: nowrap; padding: 10px 6px; border-radius: 6px; border: 1px solid var(--line);
    background: var(--surface); color: var(--text); cursor: pointer; font-size: .95rem; }
  .ans.child { border-color: #da3633; }
  .ans.not_child, .ans.not_minor { border-color: #2ea043; }
  .ans.minor { border-color: #da3633; }
  .not-char { margin-top: 6px; min-height: 2.75rem; padding: 0 .8rem; border-radius: 6px; border: 1px dashed var(--line); background: none; color: var(--muted); }
  .chars { width: 100%; border-collapse: collapse; font-size: .88rem; }
  .chars th { text-align: left; color: var(--muted); font-weight: normal; border-bottom: 1px solid var(--line); padding: 6px 8px; }
  .chars td { border-bottom: 1px solid var(--line); padding: 8px; vertical-align: top; }
  .chars tr.canon-minor td:first-child { border-left: 3px solid #da3633; }
  .minor-badge { font-size: .75rem; color: #ff7b72; border: 1px solid #da3633; border-radius: 8px; padding: 0 6px; }
  .ev-cell { max-width: 60ch; }
  .char-answer { min-width: 22.5rem; }
  .char-answer input { width: 100%; box-sizing: border-box; margin-bottom: 6px; padding: 4px 6px; background: var(--input, var(--surface));
    color: var(--text); border: 1px solid var(--line); border-radius: 4px; }
  .char-answer .ans { padding: 6px; font-size: .85rem; }
  .ans:disabled { opacity: .5; cursor: default; }
  kbd { font-size: .75rem; border: 1px solid var(--line); border-radius: 3px; padding: 0 4px; color: var(--muted); }
  .ans.small { flex: 0 0 auto; padding: 4px 12px; font-size: .85rem; }
  .cell { padding: 0; border: 2px solid transparent; border-radius: 6px; background: var(--surface); cursor: pointer; aspect-ratio: 1; overflow: hidden; }
  .cell img { width: 100%; height: 100%; object-fit: cover; display: block; }
  li.picked .cell { border-color: var(--accent); }
  .pool-cell { display: block; }
  .cap { font-size: .78rem; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .bar-why { display: none; }
  .open-card { width: 100%; min-height: 2.75rem; margin: .25rem 0 .5rem; border-radius: 8px; border: 1px solid #2ea043; background: #2ea04322; color: inherit; font-weight: 600; }
  .not-owner { margin: .5rem 0; padding: .6rem .8rem; border: 1px solid #d29922; border-radius: 6px; overflow-wrap: anywhere; }
  .sign-in { display: inline-flex; align-items: center; min-height: 2.75rem; padding: 0 1rem; margin-left: .5rem;
             border-radius: 6px; background: var(--accent, #2f81f7); color: #fff; text-decoration: none; font-weight: 600; }
  @media (max-width: 56.25em) {
    .side { position: static; padding-bottom: 9.5rem; }   /* room above the phone's answer bar */
    /* the picture and the answer bar on one screen */
    .big img { max-height: calc(100dvh - 15rem); }
    .answer-bar { position: fixed; left: 0; right: 0; bottom: 0; z-index: 30; display: grid; gap: .4rem;
                  padding: .5rem max(.5rem, env(safe-area-inset-right)) calc(.5rem + env(safe-area-inset-bottom)) max(.5rem, env(safe-area-inset-left));
                  background: var(--surface, #161b22); border-top: 1px solid var(--line); box-shadow: 0 -4px 16px #0006; }
    .bar-why { display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
               margin: 0; font-size: .85rem; line-height: 1.35; overflow-wrap: anywhere; }
    .answer-bar .answers { flex-wrap: nowrap; }
    .answer-bar .ans { min-height: 2.75rem; min-width: 0; flex: 1 1 0; white-space: normal; }
  }
</style>
