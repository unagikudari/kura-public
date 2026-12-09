<script lang="ts">
  // The tag review on a phone as one card, the same shape as the age check's (owner 12-06: 「表示領域が狭い」 — the
  // question, counts and notes took half the screen): the picture fills the screen; the counts are one small line on
  // top (tap: the full page); the question is one line above the answers; right = present, left = absent,
  // up = can't tell, past 30% of the width only; ←/→ small in the corners; the answers fixed at the bottom; an answer
  // is not taken again for 300 ms; a long press opens full size with pinch. 「年齢を問う」 appears only where an age
  // question is plausible, away from the answers, behind a confirmation — and only asks (owner 12-06: no child here).
  // The gesture is the age card's (AgeCard.svelte); the two should become one component.
  type Decision = 'present' | 'absent' | 'uncertain';
  let { postId, src, tag, description = null, meta, busy, ready, canPrev, canNext, onanswer, onprev, onnext, onclose, askable = false, onaskage }: {
    postId: number; src: string; tag: string; description?: string | null; meta: string; busy: boolean; ready: boolean; canPrev: boolean; canNext: boolean;
    onanswer: (d: Decision) => void; onprev: () => void; onnext: () => void; onclose: () => void;
    askable?: boolean; onaskage?: () => Promise<void>;
  } = $props();
  const SWIPE: Record<Decision, { label: string; tone: string }> = {
    present: { label: 'ある', tone: '#2ea043' }, absent: { label: 'ない', tone: '#da3633' }, uncertain: { label: '判別できない', tone: '#8b949e' },
  };
  const BUTTONS: { value: Decision; label: string }[] = [{ value: 'absent', label: 'ない' }, { value: 'present', label: 'ある' }, { value: 'uncertain', label: '判別できない' }];
  let dx = $state(0), dy = $state(0), dragging = $state(false), leaving = $state(false), zoom = $state(false);
  let flash = $state<Decision | ''>(''), confirmAge = $state(false), asked = $state('');
  let sx = 0, sy = 0, w = 1, lockedUntil = 0, pressTimer: ReturnType<typeof setTimeout> | undefined;
  const dir = $derived<Decision | ''>(Math.abs(dx) < 12 && Math.abs(dy) < 12 ? '' : (-dy > Math.abs(dx) ? 'uncertain' : dx > 0 ? 'present' : 'absent'));
  const strength = $derived(Math.min(1, Math.max(Math.abs(dx), -dy) / (w * 0.3)));
  $effect(() => { void postId; confirmAge = false; asked = ''; });
  function answer(d: Decision) {
    const now = performance.now();
    if (busy || !ready || now < lockedUntil) return;
    lockedUntil = now + 300;
    flash = d; setTimeout(() => { if (flash === d) flash = ''; }, 250);
    onanswer(d);
  }
  function down(e: PointerEvent) {
    if (busy || leaving || !ready) return;
    const el = e.currentTarget as HTMLElement; el.setPointerCapture(e.pointerId);
    w = el.clientWidth || 1; sx = e.clientX; sy = e.clientY; dx = dy = 0; dragging = true;
    pressTimer = setTimeout(() => { if (Math.abs(dx) < 8 && Math.abs(dy) < 8) { dragging = false; zoom = true; } }, 550);
  }
  function move(e: PointerEvent) { if (!dragging) return; dx = e.clientX - sx; dy = Math.min(0, e.clientY - sy) || (e.clientY - sy) * 0.2; }
  function up() {
    clearTimeout(pressTimer);
    if (!dragging) return; dragging = false;
    if (Math.max(Math.abs(dx), -dy) < w * 0.3 || !dir) { dx = dy = 0; return; }
    const d = dir as Decision; leaving = true;
    dx = d === 'uncertain' ? 0 : Math.sign(dx) * w * 1.6; dy = d === 'uncertain' ? -w * 2 : dy;
    setTimeout(() => { answer(d); leaving = false; dx = dy = 0; }, 180);
  }
  async function askAge() {
    try { await onaskage?.(); asked = '年齢の問いに回しました'; } catch (e) { asked = `回せませんでした (${(e as Error).message})`; }
    confirmAge = false;
  }
  import TagDefinition from '#lib/components/TagDefinition.svelte';
</script>

<div class="card-layer" data-review-card={postId}>
  <div class="card-top">
    <button type="button" class="card-meta" onclick={onclose} aria-label="ページ全体 (説明・注意・数) を開く">{meta} ▾</button>
    {#if askable}<button type="button" class="age-ask" data-review-age-ask onclick={() => (confirmAge = true)}>年齢?</button>{/if}
  </div>
  {#if confirmAge}
    <div class="age-confirm" role="dialog" aria-label="年齢を問う" data-review-age-confirm>
      <p>この絵の年齢を owner の年齢の確認に回す？ (ここでは子どもと記録しない)</p>
      <div><button type="button" onclick={askAge}>回す</button><button type="button" onclick={() => (confirmAge = false)}>やめる</button></div>
    </div>
  {/if}
  {#if asked}<p class="asked" role="status">{asked}</p>{/if}
  <TagDefinition name={tag} {description} />
  <div class="card-stack">
    {#key postId}
      <div class="card-pic" role="img" aria-label={`#${postId} — 右へ払う: ある、左: ない、上: 判別できない、長押し: 原寸`}
        class:dragging data-review-swipe style:transform={`translate(${dx}px, ${dy}px) rotate(${dx / 18}deg)`}
        onpointerdown={down} onpointermove={move} onpointerup={up}
        onpointercancel={() => { clearTimeout(pressTimer); dragging = false; dx = dy = 0; }} oncontextmenu={(e) => e.preventDefault()}>
        {#if src}<img src={src} alt={`#${postId}`} draggable="false" />{/if}
      </div>
    {/key}
    {#if dir && !leaving}
      <span class="swipe-word" style:color={SWIPE[dir].tone} style:border-color={SWIPE[dir].tone} style:opacity={0.3 + strength * 0.7}>{SWIPE[dir].label}</span>
    {/if}
    <button type="button" class="corner prev" disabled={busy || !canPrev} onclick={onprev} aria-label="前へ">←</button>
    <button type="button" class="corner next" disabled={busy || !canNext} onclick={onnext} aria-label="次へ">→</button>
  </div>
  <div class="card-bottom" data-review-answer-bar>
    <p class="card-q" data-review-question><b>{tag}</b> がある？</p>
    <div class="card-answers">
      {#each BUTTONS as b (b.value)}
        <button type="button" class="ans {b.value}" class:flash={flash === b.value} disabled={busy || !ready} data-review-answer={b.value}
          onclick={() => answer(b.value)}>{b.label}</button>
      {/each}
    </div>
  </div>
</div>
{#if zoom}
  <div class="zoom" data-review-zoom>
    <div class="zoom-scroll"><img src={src} alt={`#${postId} 原寸`} /></div>
    <button type="button" class="zoom-close" onclick={() => (zoom = false)}>閉じる</button>
  </div>
{/if}

<style>
  .card-layer { position: fixed; inset: 0; z-index: 1000; display: flex; flex-direction: column; background: #0d1117;
                touch-action: manipulation; padding: env(safe-area-inset-top) env(safe-area-inset-right) 0 env(safe-area-inset-left); }
  .card-top { flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: .5rem; padding: 0 .5rem; min-height: 2.25rem; }
  .card-meta { min-height: 2.25rem; min-width: 0; background: none; border: 0; color: var(--muted, #9ea7ae); font-size: .78rem; padding: 0;
               white-space: nowrap; overflow: hidden; text-overflow: ellipsis; text-align: left; }
  .age-ask { flex: 0 0 auto; min-height: 2.25rem; padding: 0 .6rem; border-radius: 999px; border: 1px solid #d29922; background: none; color: #f2cc60; font-size: .8rem; }
  .age-confirm { position: absolute; top: calc(2.5rem + env(safe-area-inset-top)); right: .5rem; left: .5rem; z-index: 5; padding: .7rem;
                 border: 1px solid #d29922; border-radius: 8px; background: #161b22; display: grid; gap: .5rem; font-size: .9rem; }
  .age-confirm div { display: flex; gap: .5rem; }
  .age-confirm button { flex: 1; min-height: 2.75rem; border-radius: 6px; border: 1px solid var(--line, #30363d); background: #21262d; color: inherit; }
  .asked { margin: 0 .5rem; font-size: .8rem; color: #f2cc60; }
  .card-stack { position: relative; flex: 1 1 auto; min-height: 0; overflow: hidden; background: #000; }
  .card-pic { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; background: #000;
              touch-action: none; transition: transform .18s ease-out; will-change: transform; }
  .card-pic.dragging { transition: none; }
  .card-pic img { width: 100%; height: 100%; object-fit: contain; display: block; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
  .swipe-word { position: absolute; top: 40%; left: 50%; transform: translate(-50%, -50%) rotate(-8deg); z-index: 2; padding: .2rem .8rem;
                border: 4px solid; border-radius: 10px; font-size: 2rem; font-weight: 800; background: #0009; white-space: nowrap; pointer-events: none; }
  .corner { position: absolute; bottom: .4rem; z-index: 3; min-width: 2.75rem; min-height: 2.75rem; border-radius: 999px; border: 0;
            background: #0008; color: #fff; font-size: 1.1rem; }
  .corner.prev { left: .4rem; } .corner.next { right: .4rem; }
  .corner:disabled { opacity: .3; }
  .card-bottom { flex: 0 0 auto; display: grid; gap: .35rem; padding: .4rem .5rem calc(.5rem + env(safe-area-inset-bottom));
                 background: #161b22; border-top: 1px solid var(--line, #30363d); }
  .card-q { margin: 0; font-size: .9rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .card-answers { display: flex; gap: .4rem; }
  .card-answers .ans { flex: 1 1 0; min-width: 0; min-height: 3rem; border-radius: 8px; border: 1px solid var(--line, #30363d);
                       background: #21262d; color: inherit; font-size: .95rem; font-weight: 600; touch-action: manipulation; transition: background .15s; }
  .ans.present { border-color: #2ea043; } .ans.absent { border-color: #da3633; }
  .ans.present.flash { background: #2ea043; } .ans.absent.flash { background: #da3633; } .ans.uncertain.flash { background: #6e7681; }
  .ans:disabled { opacity: .55; }
  .zoom { position: fixed; inset: 0; z-index: 1001; background: #000; }
  .zoom-scroll { position: absolute; inset: 0; overflow: auto; touch-action: pan-x pan-y pinch-zoom; }
  .zoom-scroll img { display: block; max-width: none; }
  .zoom-close { position: absolute; top: calc(.5rem + env(safe-area-inset-top)); right: .5rem; min-height: 2.75rem; padding: 0 1rem;
                border-radius: 999px; border: 0; background: #000a; color: #fff; font-weight: 600; }
</style>
