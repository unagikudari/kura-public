<script lang="ts">
  // The age check on a phone as one card (owner 12-06, iPhone): a half-transparent card in the middle of the screen,
  // the page showing around it — a tap outside the card closes it, so the filters behind are one tap away (owner 12-06:
  // 『半透明で画面中央で重なる形でいい』). The picture fills the card between a one-line top and the answer area; the reason is one line inside the answer area, never over the picture; no neighbours. A long press
  // opens it at full size with pinch zoom. An answer is not taken again for 300 ms (the next card's button
  // sits in the same place — a double tap must not answer twice), and the pressed button flashes.
  import { AGE_ANSWERS, AGE_REASON, evidenceText } from '#lib/age/labels.ts';
  import type { AgeAnswer } from '#lib/api.ts';
  import Layer from '#lib/layout/Layer.svelte';
  import TagDefinition from '#lib/components/TagDefinition.svelte';
  type Row = { post_id: number; reasons: string[]; evidence: Record<string, unknown>; note: string;
    tags?: { name: string; description: string | null }[] };
  let { row, next = null, src, total, busy, onanswer, onclose, undoable = false, onundo }: {
    row: Row; next?: Row | null; src: (id: number) => string; total: number; busy: boolean;
    onanswer: (v: AgeAnswer) => void; onclose: () => void; undoable?: boolean; onundo?: () => void;
  } = $props();
  // swipe (owner 12-06: 「tinder のように」): right = not a child, left = a child, up = don't know; the card tilts and
  // says which while it moves, and answers only when let go past 30% of the width — brought back, it answers nothing
  const SWIPE: Record<string, { label: string; tone: string }> = {
    not_child: { label: '子どもではない', tone: '#2ea043' }, child: { label: '子ども', tone: '#da3633' }, unknown: { label: '分からない', tone: '#8b949e' },
  };
  let dx = $state(0), dy = $state(0), dragging = $state(false), leaving = $state(false);
  let sx = 0, sy = 0, w = 1, pressTimer: ReturnType<typeof setTimeout> | undefined;
  const dir = $derived<AgeAnswer | ''>(Math.abs(dx) < 12 && Math.abs(dy) < 12 ? '' : (-dy > Math.abs(dx) ? 'unknown' : dx > 0 ? 'not_child' : 'child'));
  const strength = $derived(Math.min(1, Math.max(Math.abs(dx), -dy) / (w * 0.3)));
  function down(e: PointerEvent) {
    if (busy || leaving) return;
    const el = e.currentTarget as HTMLElement; el.setPointerCapture(e.pointerId);
    w = el.clientWidth || 1; sx = e.clientX; sy = e.clientY; dx = dy = 0; dragging = true;
    pressTimer = setTimeout(() => { if (Math.abs(dx) < 8 && Math.abs(dy) < 8) { dragging = false; zoom = true; } }, 550);   // long press: full size
  }
  function move(e: PointerEvent) { if (!dragging) return; dx = e.clientX - sx; dy = Math.min(0, e.clientY - sy) || (e.clientY - sy) * 0.2; }
  function up() {
    clearTimeout(pressTimer);
    if (!dragging) return; dragging = false;
    const past = Math.max(Math.abs(dx), -dy) >= w * 0.3;
    if (!past || !dir) { dx = dy = 0; return; }
    const v = dir as AgeAnswer;
    leaving = true;
    dx = v === 'unknown' ? 0 : Math.sign(dx) * w * 1.6; dy = v === 'unknown' ? -w * 2 : dy;
    setTimeout(() => { answer(v); leaving = false; dx = dy = 0; }, 180);
  }
  let zoom = $state(false);
  let flash = $state<AgeAnswer | ''>('');
  let lockedUntil = 0;
  const why = $derived([row.reasons.map(r => AGE_REASON[r] ?? r).join('・'), evidenceText(row.reasons[0] ?? '', row.evidence)]
    .filter(Boolean).join(' — '));
  function answer(v: AgeAnswer) {
    const now = performance.now();
    if (busy || now < lockedUntil) return;
    lockedUntil = now + 300;
    flash = v; setTimeout(() => { if (flash === v) flash = ''; }, 250);
    onanswer(v);
  }
</script>

<Layer level="card" center onoutside={onclose}>
<div class="card-layer" data-age-card={row.post_id}>
  <div class="card-top">
    <button type="button" class="card-title" onclick={onclose} aria-label="一覧と絞り込みを開く">年齢の確認 {total} 件 ▾</button>
    {#if undoable}<button type="button" class="card-undo" data-age-undo onclick={() => onundo?.()}>↶ 取り消し</button>{/if}
    <a class="card-id" href={`/post/${row.post_id}`}>#{row.post_id}</a>
  </div>
  {#each row.tags ?? [] as t (t.name)}<TagDefinition name={t.name} description={t.description} />{/each}
  <div class="card-stack">
    {#if next}<div class="card-pic under" aria-hidden="true"><img src={src(next.post_id)} alt="" draggable="false" /></div>{/if}
    {#key row.post_id}
      <div class="card-pic" role="img" aria-label={`#${row.post_id} — 右へ払う: 子どもではない、左: 子ども、上: 分からない、長押し: 原寸`}
        class:dragging class:leaving data-age-swipe
        style:transform={`translate(${dx}px, ${dy}px) rotate(${dx / 18}deg)`}
        onpointerdown={down} onpointermove={move} onpointerup={up} onpointercancel={() => { clearTimeout(pressTimer); dragging = false; dx = dy = 0; }}
        oncontextmenu={(e) => e.preventDefault()}>
        <img src={src(row.post_id)} alt={`#${row.post_id}`} draggable="false" />
      </div>
    {/key}
    {#if dir && !leaving}
      <span class="swipe-word" data-age-swipe-word={dir} style:color={SWIPE[dir].tone} style:border-color={SWIPE[dir].tone}
        style:opacity={0.3 + strength * 0.7}>{SWIPE[dir].label}</span>
    {/if}
  </div>
  <div class="card-bottom" data-age-answer-bar>
    <p class="card-why" data-age-why>{why}</p>
    <div class="card-answers">
      {#each AGE_ANSWERS as a (a.value)}
        <button type="button" class="ans {a.value}" class:flash={flash === a.value} disabled={busy} data-age-answer={a.value}
          onclick={() => answer(a.value)}>{a.label}</button>
      {/each}
    </div>
  </div>
</div>
</Layer>
{#if zoom}
  <div class="zoom" data-age-zoom>
    <div class="zoom-scroll"><img src={src(row.post_id)} alt={`#${row.post_id} 原寸`} /></div>
    <button type="button" class="zoom-close" onclick={() => (zoom = false)}>閉じる</button>
  </div>
{/if}

<style>
  .card-layer { display: flex; flex-direction: column; inline-size: min(100%, 28rem); block-size: calc(100dvh - 2rem);
                background: #0d1117d9; border: 1px solid var(--line, #30363d); border-radius: 12px; overflow: hidden;
                box-shadow: 0 .5rem 2rem #000a; touch-action: manipulation; }
  .card-top { flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: .5rem; padding: 0 .5rem; min-height: 2.75rem; }
  .card-title { min-height: 2.75rem; background: none; border: 0; color: inherit; font-weight: 700; font-size: 1rem; padding: 0 .25rem; }
  .card-id { color: var(--muted, #9ea7ae); font-size: .85rem; }
  .card-stack { position: relative; flex: 1 1 auto; min-height: 0; overflow: hidden; background: #000; }
  .card-pic { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center; background: #000;
              touch-action: none; transition: transform .18s ease-out; will-change: transform; }
  .card-pic.dragging { transition: none; }
  .card-pic.under { transform: scale(.96); filter: brightness(.6); transition: none; }
  .swipe-word { position: absolute; top: 40%; left: 50%; transform: translate(-50%, -50%) rotate(-8deg); z-index: 2; padding: .2rem .8rem;
                border: 4px solid; border-radius: 10px; font-size: 2rem; font-weight: 800; background: #0009; white-space: nowrap; pointer-events: none; }
  .card-undo { min-height: 2.75rem; padding: 0 .8rem; border-radius: 999px; border: 1px solid var(--line, #30363d); background: #21262d; color: inherit; font-weight: 600; }
  .card-pic img { width: 100%; height: 100%; object-fit: contain; display: block; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
  .card-bottom { flex: 0 0 auto; display: grid; gap: .35rem; padding: .4rem .5rem calc(.5rem + env(safe-area-inset-bottom));
                 background: #161b22; border-top: 1px solid var(--line, #30363d); }
  .card-why { margin: 0; font-size: .85rem; line-height: 1.3; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .card-answers { display: flex; gap: .4rem; }
  .card-answers .ans { flex: 1 1 0; min-width: 0; min-height: 3rem; border-radius: 8px; border: 1px solid var(--line, #30363d);
                       background: #21262d; color: inherit; font-size: .95rem; font-weight: 600; touch-action: manipulation; transition: background .15s; }
  .ans.child { border-color: #da3633; } .ans.not_child { border-color: #2ea043; }
  .ans.child.flash { background: #da3633; } .ans.not_child.flash { background: #2ea043; } .ans.unknown.flash { background: #6e7681; }
  .ans:disabled { opacity: .55; }
  .zoom { position: fixed; inset: 0; z-index: 1001; background: #000; }
  .zoom-scroll { position: absolute; inset: 0; overflow: auto; touch-action: pan-x pan-y pinch-zoom; }
  .zoom-scroll img { display: block; max-width: none; }
  .zoom-close { position: absolute; top: calc(.5rem + env(safe-area-inset-top)); right: .5rem; min-height: 2.75rem; padding: 0 1rem;
                border-radius: 999px; border: 0; background: #000a; color: #fff; font-weight: 600; }
</style>
