<script module lang="ts">
  /** Where a time sits on the log axis (10 ms … 30 s), as a percentage of the track. */
  const LO = Math.log10(10), HI = Math.log10(30_000);
  export function axisPercent(ms: number): number {
    const v = (Math.log10(Math.max(ms, 10)) - LO) / (HI - LO);
    return Math.min(100, Math.max(0, v * 100));
  }
  /** The owner's lines (2026-11-29): 40 ms target, up to 200 ms an issue, beyond it an incident. */
  export function band(ms: number | null, target = 40, issue = 200): 'target' | 'issue' | 'incident' | null {
    if (ms === null) return null;
    return ms <= target ? 'target' : ms <= issue ? 'issue' : 'incident';
  }
</script>

<script lang="ts">
  // Per screen, measured in the viewers' own browsers (lib/paintTiming.ts → api/routers/client_timing.py):
  // the slowest API answer a visit waited for, and the time until every image in view was drawn.
  import { BASE } from '#lib/api.ts';
  import { t } from '#lib/i18n/index.ts';
  const m = t().pages.screenTimings;
  // Shown inside the dashboard's 画面の評価 pane, which stays mounted while hidden: ask only once shown.
  let { active = true }: { active?: boolean } = $props();

  type Row = { screen: string; n: number; timed_out: number; api_p50: number | null; api_p95: number | null;
               media_p50: number | null; media_p95: number | null };
  type Body = { days: number; available: boolean; target_ms: number; issue_ms: number; screens: Row[] };
  let body = $state<Body | null>(null);
  let error = $state('');
  let days = $state(7);

  async function load() {
    try {
      const res = await fetch(`${BASE}/api/client-timing/screens?days=${days}`, { cache: 'no-store' });
      if (!res.ok) throw new Error(String(res.status));
      body = await res.json(); error = '';
    } catch (e) { error = (e as Error).message; }
  }
  let started = false;
  $effect(() => { if (active && !started) { started = true; void load(); } });
  const ms = (v: number | null) => v === null ? '—' : v < 1000 ? `${Math.round(v)} ms` : `${(v / 1000).toFixed(1)} s`;
  const TICKS = [10, 100, 1000, 10_000];
</script>

{#snippet track(label: string, p50: number | null, p95: number | null)}
  {@const worst = band(p95, body?.target_ms, body?.issue_ms)}
  <div class="measure" title={`${label}: p50 ${ms(p50)} · p95 ${ms(p95)}`}>
    <span class="what">{label}</span>
    <span class="nums"><b>{ms(p50)}</b> / {ms(p95)}{#if worst === 'incident'}<span class="flag incident">{m.overIssue}</span>{:else if worst === 'issue'}<span class="flag">{m.issue}</span>{/if}</span>
    <div class="track" aria-hidden="true">
      <span class="line target" style:left="{axisPercent(body?.target_ms ?? 40)}%"></span>
      <span class="line issue" style:left="{axisPercent(body?.issue_ms ?? 200)}%"></span>
      {#if p50 !== null && p95 !== null}
        <span class="range" style:left="{axisPercent(p50)}%" style:width="{Math.max(0, axisPercent(p95) - axisPercent(p50))}%"></span>
        <span class="dot p95" style:left="{axisPercent(p95)}%"></span>
        <span class="dot p50" style:left="{axisPercent(p50)}%"></span>
      {/if}
    </div>
  </div>
{/snippet}

<section class="card timings" aria-labelledby="screen-timings-title">
  <div class="head">
    <h2 id="screen-timings-title">{m.title}</h2>
    <select bind:value={days} onchange={load} aria-label={m.window}>
      {#each [1, 7, 30] as d (d)}<option value={d}>{m.days(d)}</option>{/each}
    </select>
  </div>
  <p class="lead">{m.lead}</p>
  {#if error}<p class="muted">{m.failed(error)}</p>
  {:else if !body}<p class="muted">…</p>
  {:else if !body.available}<p class="muted">{m.unavailable}</p>
  {:else if !body.screens.length}<p class="muted">{m.empty}</p>
  {:else}
    <div class="legend" aria-hidden="true">
      <span><span class="dot p50 inline"></span>p50</span><span><span class="dot p95 inline"></span>p95</span>
      <span><span class="line target inline"></span>{body.target_ms} ms {m.target}</span>
      <span><span class="line issue inline"></span>{body.issue_ms} ms {m.issueLine}</span>
    </div>
    <div class="measure scale-row" aria-hidden="true">
      <span></span><span></span>
      <div class="scale">{#each TICKS as tick (tick)}<span style:left="{axisPercent(tick)}%">{ms(tick)}</span>{/each}</div>
    </div>
    <ul class="rows">
      {#each body.screens as row (row.screen)}
        <li>
          <div class="screen"><code>{row.screen}</code><span class="n">{m.visits(row.n)}{#if row.timed_out}, {m.timedOut(row.timed_out)}{/if}</span></div>
          {@render track(m.api, row.api_p50, row.api_p95)}
          {@render track(m.media, row.media_p50, row.media_p95)}
        </li>
      {/each}
    </ul>
    <!-- The same numbers as a table, for reading and for screen readers. -->
    <details><summary>{m.asTable}</summary>
      <table>
        <thead><tr><th>{m.screen}</th><th>n</th><th>{m.api} p50</th><th>p95</th><th>{m.media} p50</th><th>p95</th></tr></thead>
        <tbody>{#each body.screens as row (row.screen)}<tr><td><code>{row.screen}</code></td><td>{row.n}</td><td>{ms(row.api_p50)}</td><td>{ms(row.api_p95)}</td><td>{ms(row.media_p50)}</td><td>{ms(row.media_p95)}</td></tr>{/each}</tbody>
      </table>
    </details>
  {/if}
</section>

<style>
  .timings { margin: var(--control-gap) 0 16px; background: var(--surface); border: 1px solid var(--line); border-radius: var(--control-radius); padding: 12px; }
  .head { display: flex; align-items: center; gap: 8px; justify-content: space-between; }
  h2 { font-size: 13px; margin: 0; }
  select { min-height: var(--control-height); background: var(--background); color: var(--text); border: 1px solid var(--line); border-radius: var(--control-radius); font: inherit; }
  .lead, .muted { color: var(--muted); font-size: 12px; margin: 6px 0; }
  .legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 11px; color: var(--muted); margin: 8px 0 4px; }
  .legend > span { display: inline-flex; align-items: center; gap: 5px; }
  .scale { position: relative; height: 14px; font-size: 10px; color: var(--muted); }
  .scale span { position: absolute; transform: translateX(-50%); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .scale span:first-child { transform: none; }
  .rows { list-style: none; margin: 0; padding: 0; }
  .rows li { padding: 8px 0; border-top: 1px solid var(--line); }
  .screen { display: flex; justify-content: space-between; gap: 8px; font-size: 12px; margin-bottom: 4px; }
  .screen code { overflow-wrap: anywhere; }
  .n { color: var(--muted); white-space: nowrap; }
  .measure { display: grid; grid-template-columns: 4.5em 13.5em 1fr; align-items: center; gap: 8px; font-size: 12px; min-height: 22px; }
  .what { color: var(--muted); }
  .nums { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .flag { margin-left: 6px; padding: 0 4px; border-radius: 3px; font-size: 10px; border: 1px solid #8a7440; color: #e5c98a; }
  .flag.incident { border-color: #9a4a4a; color: #f0b4b4; }
  .track { position: relative; height: 14px; background: color-mix(in srgb, var(--line) 35%, transparent); border-radius: 3px; }
  .line { position: absolute; top: -2px; bottom: -2px; width: 0; border-left: 1px dashed #8f99a1; }
  .line.issue { border-left: 1px solid #c79a5a; }
  .line.inline { position: static; display: inline-block; height: 12px; }
  .range { position: absolute; top: 6px; height: 2px; background: var(--accent); opacity: .55; }
  .dot { position: absolute; top: 3px; width: .5rem; height: 8px; margin-left: -4px; border-radius: 50%; box-sizing: border-box; }
  .dot.p50 { background: var(--accent); box-shadow: 0 0 0 2px var(--surface); }
  .dot.p95 { border: 2px solid var(--accent); background: var(--surface); }
  .dot.inline { position: static; display: inline-block; margin: 0; }
  details { margin-top: 8px; font-size: 12px; }
  table { width: 100%; border-collapse: collapse; margin-top: 6px; font-variant-numeric: tabular-nums; }
  th, td { text-align: right; padding: 3px 4px; border-bottom: 1px solid var(--line); }
  th:first-child, td:first-child { text-align: left; }
  @media (max-width: 30em) {
    .measure { grid-template-columns: 4em 1fr; }
    .track, .scale { grid-column: 1 / -1; }
    .scale-row > span { display: none; }
  }
</style>
