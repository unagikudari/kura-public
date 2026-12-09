<script lang="ts">
  import { onMount, tick } from 'svelte';
  import { prefetchReview } from '#lib/tagger/reviewPrefetch.ts';

  type Review = { tag: string; label: string; remaining: number; href: string };
  type ReviewResponse = { queues: Review[]; pending_total: number };
  type Temperature = { host: string; celsius: number; observed_at: number; level?: string };
  type Runtime = {
    state: string;
    release?: { release_id: number; generation: number } | null;
    maximum_temperature?: Temperature | null;
  };
  type Action = { label: string; href?: string };
  type TagRow = { tag: string; state: 'running' | 'passed' | 'stopped'; state_label: string; reason: string; action: Action; at: string | null; attempts: number | null };
  type Learning = {
    jobs: {
      running: { tag: string; since: string; state: 'running' | 'retry'; retry_after: string | null }[];
      last: { tag: string; at: string; passed: boolean; reason: string } | null;
      next: { tag: string | null; at: string | null } | null;
    };
    tags: TagRow[];
    results: {
      judged: number; approved: number;
      last_approved: { tag: string; version: number; at: string } | null;
      release: { release_id: number; generation: number; at: string } | null;
    };
  };
  // Wide screens have room for the whole list's head; phones keep it short.
  let shown = $state(12);
  let reviews = $state<ReviewResponse>();
  let runtime = $state<Runtime>();
  let learning = $state<Learning>();
  let learningFailed = $state(false);
  let expanded = $state(false);
  let allTags = $state(false);
  let busy = $state(false);
  let failed = $state(false);
  let clock = $state(Date.now());
  let request: AbortController | undefined;
  let runtimeRequest: AbortController | undefined;
  let learningRequest: AbortController | undefined;
  const temperature = $derived(runtime?.maximum_temperature);
  const age = $derived(temperature ? Math.max(0, Math.floor((clock / 1000 - temperature.observed_at) / 60)) : null);
  const fresh = $derived(temperature && clock / 1000 - temperature.observed_at <= 150 ? temperature : null);
  const more = $derived(Math.max(0, (reviews?.pending_total ?? 0) - (reviews?.queues.length ?? 0)));
  const active = $derived(learning?.jobs.running.find(job => job.state === 'running'));
  const counts = $derived({
    running: learning?.tags.filter(row => row.state === 'running').length ?? 0,
    passed: learning?.tags.filter(row => row.state === 'passed').length ?? 0,
    stopped: learning?.tags.filter(row => row.state === 'stopped').length ?? 0,
  });
  const visibleTags = $derived(allTags ? learning?.tags ?? [] : (learning?.tags ?? []).slice(0, shown));

  const time = (value: string) => new Date(value).toLocaleString('ja-JP', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  const minutes = (value: string) => Math.max(0, Math.round((clock - Date.parse(value)) / 60000));

  async function loadReviews(all = expanded) {
    request?.abort();
    const current = request = new AbortController();
    busy = true;
    try {
      const url = '/api/tagger-dashboard/review-queues/compact' + (all ? '?all_pending=true' : '');
      const response = await fetch(url, { cache: 'no-store',
        signal: AbortSignal.any([current.signal, AbortSignal.timeout(4000)]) });
      if (!response.ok) throw new Error();
      const value: ReviewResponse = await response.json();
      if (!Array.isArray(value.queues) || !Number.isInteger(value.pending_total)) throw new Error();
      if (current.signal.aborted) return;
      reviews = value;
      failed = false;
      expanded = all;
      await tick();
      if (!current.signal.aborted && value.queues[0]) prefetchReview(value.queues[0].href);
    } catch {
      if (!current.signal.aborted) failed = true;
    } finally {
      if (request === current) busy = false;
    }
  }

  async function loadRuntime() {
    runtimeRequest?.abort();
    const current = runtimeRequest = new AbortController();
    try {
      const response = await fetch('/api/tagger-dashboard/summary/compact', { cache: 'no-store',
        signal: AbortSignal.any([current.signal, AbortSignal.timeout(4000)]) });
      if (!response.ok) throw new Error();
      const value: Runtime = await response.json();
      if (!current.signal.aborted) runtime = value;
    } catch {
      if (!current.signal.aborted) runtime = undefined;
    }
  }

  async function loadLearning() {
    learningRequest?.abort();
    const current = learningRequest = new AbortController();
    try {
      const response = await fetch('/api/tagger-dashboard/learning/compact', { cache: 'no-store',
        signal: AbortSignal.any([current.signal, AbortSignal.timeout(6000)]) });
      if (!response.ok) throw new Error();
      const value: Learning = await response.json();
      if (!Array.isArray(value?.tags) || !value.jobs) throw new Error();
      if (!current.signal.aborted) { learning = value; learningFailed = false; }
    } catch {
      if (!current.signal.aborted) learningFailed = true;
    }
  }

  onMount(() => {
    if (window.matchMedia('(min-width: 93.75em)').matches) shown = Math.max(12, Math.floor((window.innerHeight - 160) / 57));
    const update = () => {
      clock = Date.now();
      if (!document.hidden) { void loadReviews(); void loadRuntime(); void loadLearning(); }
    };
    update();
    const timer = setInterval(update, 60_000);
    document.addEventListener('visibilitychange', update);
    return () => {
      request?.abort();
      runtimeRequest?.abort();
      learningRequest?.abort();
      clearInterval(timer);
      document.removeEventListener('visibilitychange', update);
    };
  });
</script>

<section class="focus" aria-label="Tagger の概要">
  <section class="column" aria-labelledby="review-focus-title">
    <h1 id="review-focus-title">答えてほしいもの {#if reviews}<span>{reviews.pending_total}</span>{/if}</h1>
    {#if reviews?.queues.length}
      <ul class="panel">
        {#each reviews.queues as review (review.href)}
          <li>
            <a class="row" href={review.href}>
              <span class="identity"><strong>{review.tag}</strong><small class:blocking={review.label === '学習を止めている'}>{review.label}</small></span>
              <span class="amount">残り {review.remaining} 枚 <span aria-hidden="true">›</span></span>
            </a>
          </li>
        {/each}
        {#if more}
          <li><button type="button" class="more" disabled={busy} onclick={() => loadReviews(true)}>ほか {more} 件を表示 <span aria-hidden="true">›</span></button></li>
        {/if}
      </ul>
    {:else if reviews && !failed}
      <p>今答えるものはありません</p>
    {:else if !failed}
      <p role="status">審査を取得中…</p>
    {/if}
    {#if failed}<p role="alert">審査を取得できません <button type="button" onclick={() => loadReviews()}>再試行</button></p>{/if}
  </section>

  <section class="column" aria-labelledby="learning-focus-title">
    <h2 id="learning-focus-title">学習の状態
      {#if learning}<span><b class="running">学習中 {counts.running}</b> · <b class="passed">合格 {counts.passed}</b> · <b class="stopped">止まっている {counts.stopped}</b></span>{/if}
    </h2>
    {#if learning?.tags.length}
      <ul class="panel">
        {#each visibleTags as row (row.tag)}
          <li>
            {#if row.action.href}
              <a class="row tag-row" href={row.action.href}>
                <span class="identity"><strong>{row.tag}</strong><small>{row.reason}</small></span>
                <span class="state"><em class={row.state}>{row.state_label}</em><span class="go">{row.action.label} ›</span></span>
              </a>
            {:else}
              <div class="row tag-row">
                <span class="identity"><strong>{row.tag}</strong><small>{row.reason}</small></span>
                <span class="state"><em class={row.state}>{row.state_label}</em><small>{row.action.label}</small></span>
              </div>
            {/if}
          </li>
        {/each}
        {#if !allTags && learning.tags.length > shown}
          <li><button type="button" class="more" onclick={() => (allTags = true)}>ほか {learning.tags.length - shown} タグを表示 <span aria-hidden="true">›</span></button></li>
        {/if}
      </ul>
    {:else if learning}
      <p>直近 7 日の学習はありません</p>
    {:else if !learningFailed}
      <p role="status">学習の状態を取得中…</p>
    {/if}
    {#if learningFailed}<p role="alert">学習の状態を取得できません <button type="button" onclick={() => loadLearning()}>再試行</button></p>{/if}
  </section>

  <section class="column" aria-labelledby="runtime-focus-title">
    <h2 id="runtime-focus-title">稼働状況</h2>
    <dl class="panel">
      <div><dt>いま</dt><dd>
        {#if active}<strong>{active.tag}</strong> を学習中 <time datetime={active.since}>{minutes(active.since)}分経過</time>
        {:else if learning}待機中{:else}観測なし{/if}
      </dd></div>
      <div><dt>前回</dt><dd>
        {#if learning?.jobs.last}
          <strong>{learning.jobs.last.tag}</strong> <span class={learning.jobs.last.passed ? 'passed' : 'stopped'}>{learning.jobs.last.reason}</span>
          <time datetime={learning.jobs.last.at}>{time(learning.jobs.last.at)}</time>
        {:else}観測なし{/if}
      </dd></div>
      <div><dt>次</dt><dd>
        {#if active}今の学習が終わってから
        {:else if learning?.jobs.next}
          {learning.jobs.next.tag ?? '新しい訂正を確認'}{#if learning.jobs.next.at} <time datetime={learning.jobs.next.at}>{time(learning.jobs.next.at)} ごろ</time>{/if}
        {:else}観測なし{/if}
      </dd></div>
      <div><dt>公開版</dt><dd>{runtime?.release ? `R${runtime.release.release_id} · 世代 ${runtime.release.generation}` : '観測なし'}</dd></div>
      <div><dt>最高温度</dt><dd>
        {#if fresh}
          <span class:danger={fresh.level === 'crit' || (!fresh.level && fresh.celsius >= 90)}
                class:warning={fresh.level === 'warn' || (!fresh.level && fresh.celsius >= 80 && fresh.celsius < 90)}>
            {fresh.host} {Math.round(fresh.celsius)}°C
          </span>
          <time datetime={new Date(fresh.observed_at * 1000).toISOString()}>{age}分前</time>
        {:else}観測なし{/if}
      </dd></div>
    </dl>

    <h2 class="results-title">結果（7 日間）</h2>
    <dl class="panel">
      {#if learning}
        <div><dt>判定</dt><dd>{learning.results.judged} 回 · 合格 <strong class:passed={learning.results.approved > 0}>{learning.results.approved}</strong> タグ</dd></div>
        <div><dt>最後の合格</dt><dd>
          {#if learning.results.last_approved}{learning.results.last_approved.tag} v{learning.results.last_approved.version} <time datetime={learning.results.last_approved.at}>{time(learning.results.last_approved.at)}</time>{:else}なし{/if}
        </dd></div>
        <div><dt>最後の公開</dt><dd>
          {#if learning.results.release}R{learning.results.release.release_id} <time datetime={learning.results.release.at}>{time(learning.results.release.at)}</time>{:else}なし{/if}
        </dd></div>
      {:else}
        <div><dt>判定</dt><dd>観測なし</dd></div>
      {/if}
    </dl>
  </section>
</section>

<style>
  /* Use the width: three columns side by side on wide screens, stacked on narrow ones. */
  .focus { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 24rem), 1fr)); gap: 1.25rem 1.5rem;
           align-items: start; box-sizing: border-box; padding: 0 20px; }
  @media (min-width: 93.75em) { .focus { grid-template-columns: minmax(0, 1fr) minmax(0, 1.35fr) minmax(0, .85fr); } }
  .column { min-width: 0; }
  h1, h2 { display: flex; flex-wrap: wrap; align-items: baseline; gap: .2rem .5rem; margin: 0 0 .65rem; font-size: 1.1rem; }
  h1 > span, h2 > span { color: var(--muted, #a4afbf); font-size: .82rem; font-weight: 400; }
  h2 b { font-weight: 600; }
  .results-title { margin-top: 1.25rem; font-size: 1rem; }
  .panel { list-style: none; margin: 0; padding: 0; border: 1px solid var(--line, #303946); border-radius: .6rem; overflow: hidden; background: var(--surface, #181f29); }
  li + li, dl div + div { border-top: 1px solid var(--line, #303946); }
  .row, .more, dl div { display: flex; width: 100%; box-sizing: border-box; align-items: center; justify-content: space-between; gap: .65rem; padding: .45rem .8rem; }
  .row { min-height: 52px; text-decoration: none; color: inherit; }
  a.row:hover, .more:hover { background: color-mix(in srgb, currentColor 7%, transparent); }
  .identity { display: grid; gap: .1rem; min-width: 0; overflow-wrap: anywhere; }
  .identity small, .amount, time, .state small { color: var(--muted, #a4afbf); }
  .identity small { font-size: .8rem; }
  .amount { flex-shrink: 0; font-variant-numeric: tabular-nums; }
  .state { display: grid; justify-items: end; gap: .15rem; flex-shrink: 0; text-align: right; max-width: 45%; }
  .state small { font-size: .78rem; }
  .state em { font-style: normal; font-size: .75rem; padding: .05rem .45rem; border-radius: 999px; border: 1px solid currentColor; white-space: nowrap; }
  .go { color: var(--accent, #d9b36c); font-size: .85rem; white-space: nowrap; }
  .running { color: #7fb6ff; }
  .passed { color: #7fd29a; }
  .stopped { color: #edba6a; }
  .blocking { color: #edba6a !important; }
  .more { min-height: 44px; background: transparent; color: inherit; border: 0; text-align: left; cursor: pointer; }
  dt { flex-shrink: 0; color: var(--muted, #a4afbf); }
  dd { margin: 0; text-align: right; min-width: 0; overflow-wrap: anywhere; }
  time { font-size: .75rem; margin-left: .35rem; white-space: nowrap; }
  .warning { color: #edba6a; }
  .danger { color: #ff8884; }
  @media (max-width: 37.5em) { .focus { padding: 0 12px; } }
</style>
