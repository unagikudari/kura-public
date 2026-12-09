<script lang="ts">
  // The owner's age check on the image screen (#194, docs/notes/age-question-design.md §5): one chip with the
  // post's state; the owner answers from here whether or not anyone asked. Nothing here touches tags.
  // `inline` (the review screen, owner 12-05: 『年齢確認は画像の確認画面と一体、特別な作業にしない』): the three answers
  // stay on screen for the owner on every image, asked or not, and stand out when a question waits.
  import { answerAge, getAge, type AgeAnswer, type AgeDetail } from '#lib/api.ts';
  import { AGE_ANSWERS, AGE_REASON, AGE_STATE, evidenceText } from '#lib/age/labels.ts';

  let { postId, inline = false }: { postId: number; inline?: boolean } = $props();
  let detail = $state<AgeDetail | null>(null);
  let open = $state(false);
  let busy = $state(false);
  let error = $state('');

  $effect(() => {
    const id = postId;
    detail = null; open = false; error = '';
    getAge(id).then(d => { if (id === postId) detail = d; }).catch(() => {});
  });

  const st = $derived(detail?.state ? AGE_STATE[detail.state] : null);
  const openQuestion = $derived(detail?.questions.find(q => !q.withdrawn_at) ?? null);
  const carried = $derived(detail?.answered_on && detail.answered_on !== postId ? detail.answered_on : null);

  async function answer(value: AgeAnswer) {
    if (!detail || busy) return;
    busy = true; error = '';
    try {
      const next = await answerAge(postId, value, openQuestion?.id);
      detail = { ...next, can_answer: detail.can_answer };
      open = false;
      if (inline) (document.activeElement as HTMLElement | null)?.blur();   // the review's keys stay the review's
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    } finally { busy = false; }
  }
</script>

{#if inline}
  {#if detail && (detail.can_answer || detail.state)}
    <div class="age-inline" class:asked={detail.state === 'pending'} data-age-inline={detail.state ?? 'none'}
         role="group" aria-label="年齢の確認">
      <span class="what">{detail.state === 'pending' ? '年齢の確認待ち' : '年齢'}{#if carried} <small>(#{carried} の答え)</small>{/if}</span>
      {#if detail.state === 'pending' && openQuestion}
        <span class="why">{AGE_REASON[openQuestion.reason] ?? openQuestion.reason}{#if evidenceText(openQuestion.reason, openQuestion.evidence)} · {evidenceText(openQuestion.reason, openQuestion.evidence)}{/if}</span>
      {/if}
      {#if detail.can_answer}
        {#each AGE_ANSWERS as a (a.value)}
          <button type="button" class="ans {a.value}" disabled={busy} aria-pressed={detail.state === a.value}
                  data-age-answer={a.value} onclick={() => answer(a.value)}>{a.label}</button>
        {/each}
      {:else if st}<span class="chip {st.tone}">{st.label}</span>{/if}
      {#if error}<span class="error" role="alert">{error}</span>{/if}
    </div>
  {/if}
{:else if detail && (st || detail.can_answer)}
  <div class="age-check" data-age-state={detail.state ?? 'none'}>
    <button type="button" class="chip {st?.tone ?? 'muted'}" aria-expanded={open} onclick={() => (open = !open)}
      title="年齢の確認">{st ? st.label : '年齢'}</button>
    {#if open}
      <div class="age-panel" role="dialog" aria-label="年齢の確認">
        <p class="state">{st ? st.label : '年齢: 問いなし'}{#if carried} <small>(同じファイルの #{carried} への答え)</small>{/if}</p>
        {#if detail.questions.length}
          <ul class="questions">
            {#each detail.questions.slice(0, 5) as q (q.id)}
              <li class:withdrawn={q.withdrawn_at}>
                <span class="reason">{AGE_REASON[q.reason] ?? q.reason}</span>
                {#if evidenceText(q.reason, q.evidence)}<span class="ev">{evidenceText(q.reason, q.evidence)}</span>{/if}
                <span class="who">{q.asked_by} · {q.asked_at.slice(0, 10)}</span>
                {#if q.withdrawn_at}<span class="ev">取り下げ: {q.withdrawn_reason}</span>{/if}
              </li>
            {/each}
          </ul>
        {/if}
        {#if detail.can_answer}
          <div class="answers" role="group" aria-label="owner の答え">
            {#each AGE_ANSWERS as a (a.value)}
              <button type="button" class="ans {a.value}" disabled={busy} aria-pressed={detail.state === a.value}
                data-age-answer={a.value} onclick={() => answer(a.value)}>{a.label}</button>
            {/each}
          </div>
          <p class="hint">答えはタグを変えません。同じファイルの重複にも効きます。</p>
        {/if}
        {#if detail.answers.length}
          <p class="history">これまでの答え: {detail.answers.slice(0, 3).map(a => `${AGE_ANSWERS.find(x => x.value === a.answer)?.label ?? a.answer} (${a.answered_at.slice(0, 10)})`).join(' → ')}</p>
        {/if}
        {#if error}<p class="error" role="alert">{error}</p>{/if}
      </div>
    {/if}
  </div>
{/if}

<style>
  .age-check { position: relative; display: inline-flex; }
  .chip { font-size: 12px; padding: 2px 8px; border-radius: 10px; border: 1px solid var(--line);
    background: transparent; color: var(--text); cursor: pointer; white-space: nowrap; }
  .chip.warn { border-color: var(--warn, #d29922); color: var(--warn, #d29922); }
  .chip.bad { border-color: var(--bad, #da3633); color: var(--bad, #da3633); }
  .chip.good { border-color: var(--good, #2ea043); color: var(--good, #2ea043); }
  .chip.muted { color: var(--muted); }
  .age-panel { position: absolute; right: 0; top: calc(100% + 6px); z-index: 60; width: min(22.5rem, 90vw);
    background: var(--surface-raised); border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px;
    box-shadow: 0 6px 24px rgba(0,0,0,.45); font-size: 13px; }
  .state { margin: 0 0 6px; font-weight: 600; }
  .questions { list-style: none; margin: 0 0 8px; padding: 0; display: grid; gap: 4px; }
  .questions li { display: flex; flex-wrap: wrap; gap: 6px; }
  .questions li.withdrawn { opacity: .55; }
  .reason { font-weight: 600; }
  .ev, .who, .hint, .history { color: var(--muted); font-size: 12px; }
  .answers { display: flex; gap: 6px; margin: 6px 0; }
  .ans { flex: 1; padding: 6px 4px; border-radius: 6px; border: 1px solid var(--line);
    background: var(--surface); color: var(--text); cursor: pointer; }
  .ans[aria-pressed='true'] { outline: 2px solid var(--accent); }
  .ans.child { border-color: var(--bad, #da3633); }
  .ans.not_child { border-color: var(--good, #2ea043); }
  .hint, .history { margin: 4px 0 0; }
  .error { color: var(--bad, #da3633); margin: 4px 0 0; }
  .age-inline { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 13px; padding: 4px 8px;
    border: 1px solid var(--line, #333); border-radius: 6px; color: var(--muted, #999); }
  .age-inline.asked { border: 2px solid var(--warn, #d29922); color: var(--text, #ddd); background: #d2992218; }
  .age-inline .what { font-weight: 600; white-space: nowrap; }
  .age-inline.asked .what { color: var(--warn, #d29922); }
  .age-inline .why { font-size: 12px; }
  .age-inline .ans { flex: 0 0 auto; padding: 3px 10px; font-size: 13px; white-space: nowrap; }
</style>
