<script lang="ts">
  // 概要's 詳細 without the iframe (#94, the last part the frame served): the lifecycle health and the overview (from the
  // tag table's cached answer, /api/tagger-dashboard?part=overview&format=json), the experiment strip
  // (/api/tagger-dashboard/experiment, refreshed every 30 s as before) and the deployment breakdown (the frame JSON).
  // The panels are the server's own HTML, so they say what the frame said; this component only places and styles them.
  import { untrack } from 'svelte';

  let { active = true }: { active?: boolean } = $props();
  let overview = $state(''), lifecycle = $state(''), css = $state(''), experiment = $state(''), deploy = $state('');
  let error = $state('');
  let loaded = $state(false);

  async function text(url: string, ms = 30000) {
    const r = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(ms) });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r;
  }
  async function loadExperiment() {
    try {
      const html = await (await text('/api/tagger-dashboard/experiment', 10000)).text();
      const node = new DOMParser().parseFromString(html, 'text/html').getElementById('experiment-observation');
      if (node) experiment = node.outerHTML;
    } catch { /* the strip keeps its last reading; it says when it was taken */ }
  }
  export async function refresh() {
    try {
      const [ov, frame] = await Promise.all([
        text('/api/tagger-dashboard?raw=1&part=overview&format=json').then(r => r.json()),
        text('/api/tagger-dashboard?raw=1&part=frame&include_nodes=false&format=json').then(r => r.json()),
        loadExperiment(),
      ]);
      overview = ov.overview_html ?? ''; lifecycle = ov.lifecycle_html ?? ''; css = ov.css ?? '';
      deploy = frame.deploy_html ?? ''; error = '';
    } catch (e) { error = `概要の詳細集計を読めません (${(e as Error).message})。表示は前回の記録です。`; }
    finally { loaded = true; }
  }
  $effect(() => {
    if (!active) return;
    untrack(() => void refresh());
    const t = setInterval(() => { if (!document.hidden) untrack(() => void loadExperiment()); }, 60_000);
    return () => clearInterval(t);
  });

  // server times are UTC ISO in <time datetime>; show them in the viewer's time, as the frame did
  function localTimes(node: HTMLElement, _deps: unknown) {
    const run = () => node.querySelectorAll<HTMLTimeElement>('time[datetime]').forEach(t => {
      const d = new Date(t.dateTime);
      if (Number.isFinite(d.getTime())) t.textContent = d.toLocaleString();
    });
    run();
    return { update: run };
  }
</script>

<svelte:head>{@html css ? `<style data-tagger-visual>${css}</style>` : ''}</svelte:head>

<div class="tov" use:localTimes={[overview, lifecycle, experiment, deploy]}>
  {#if error}<p class="err" role="alert">{error}</p>{/if}
  {#if !loaded}<p class="mut">概要の詳細集計を読み込み中…</p>{/if}
  {@html lifecycle}
  {@html overview}
  {@html experiment}
  {@html deploy}
</div>

<style>
  .tov { padding: 8px 20px 24px; }
  .err { color: #f85149; }
  /* the server panels' classes (the tagger frame's styles, kept to what these panels use) */
  .tov :global(h1) { font-size: 14px; margin: 0 0 4px; }
  .tov :global(.mut) { opacity: .65; font-size: 12px; }
  .tov :global(.mono) { font-family: ui-monospace, monospace; }
  .tov :global(.panel) { background: var(--surface); border: 1px solid var(--line); border-radius: 6px; padding: 12px 14px; margin: 0 0 12px; }
  .tov :global(.grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(9.375rem, 1fr)); gap: 8px; }
  .tov :global(.kv) { font-size: 12px; }
  .tov :global(.kv b) { display: block; font-size: 18px; font-weight: 700; }
  .tov :global(table) { width: 100%; border-collapse: collapse; font-size: 13px; }
  .tov :global(th), .tov :global(td) { text-align: left; padding: 3px 8px; border-bottom: 1px solid var(--line); }
  .tov :global(th) { font-size: 11px; opacity: .65; white-space: nowrap; }
  .tov :global(table a), .tov :global(.panel a) { color: var(--accent); }
  .tov :global(summary) { cursor: pointer; }
  .tov :global(.perf-bad) { color: #f85149; font-weight: 700; }
  .tov :global(.perf-warn) { color: #d29922; font-weight: 600; }
  .tov :global(.perf-ok) { color: #3fb950; }
  .tov :global(.perf-fp) { color: #f85149; font-weight: 600; }
  .tov :global(.auto-go) { display: inline-block; color: #fff; background: #1f6feb; font-weight: 600; font-size: 11px; padding: 1px 6px; border-radius: 4px; }
  .tov :global(.auto-wait) { display: inline-block; color: #8b949e; border: 1px solid #30363d; font-size: 11px; padding: 1px 6px; border-radius: 4px; }
  .tov :global(.badge), .tov :global(.badge-training), .tov :global(.badge-veto) { display: inline-block; padding: 0 6px; border-radius: 4px; font-size: 11px; color: #fff; }
  .tov :global(.badge) { background: #238636; } .tov :global(.badge-training) { background: #9e6a03; } .tov :global(.badge-veto) { background: #1f6feb; }
  .tov :global(.pbar) { display: inline-block; width: 4.375rem; height: 8px; background: #30363d; border-radius: 4px; overflow: hidden; vertical-align: middle; margin-right: 6px; }
  .tov :global(.pbar-fill) { display: block; height: 100%; }
  .tov :global([hidden]) { display: none !important; }
  @media (max-width: 37.5em) { .tov { padding: 8px 12px 16px; } }
</style>
