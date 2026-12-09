<script lang="ts">
  import { poll } from '#lib/poll.ts';
  // The strip every dashboard shows under the header (owner 2026-12-05, #94): back to the index, the sibling
  // dashboards, and each one's alarm count — the same summary the index reads.
  import { page } from '$app/state';
  import { BOARDS, STATE_COLOR, STATE_LABEL, loadSummary, type CardState } from '#lib/dashboards.ts';

  let cards = $state<Record<string, CardState>>({});
  $effect(() => {
    let live = true;
    const read = () => loadSummary().then(c => { if (live) cards = c; }).catch(() => {});
    read();
    const stop = poll(read);
    return () => { live = false; stop(); };
  });
  const here = (href: string) => page.url.pathname === href || page.url.pathname.startsWith(href + '/');
  const count = (key: string) => (cards[key]?.alarms ?? []).filter(a => cards[key].state !== 'ok').reduce((n, a) => n + a.count, 0);
</script>

<nav class="dash-nav" aria-label="ダッシュボード">
  <a href="/dashboards" class:current={page.url.pathname === '/dashboards'} aria-current={page.url.pathname === '/dashboards' ? 'page' : undefined}>目次</a>
  {#each BOARDS.filter(b => !b.ops) as b (b.href)}
    {@const c = cards[b.key]}
    <a href={b.href} class:current={here(b.href)} aria-current={here(b.href) ? 'page' : undefined}>
      {b.title}
      {#if c && c.state !== 'ok'}<span class="badge" style:border-color={STATE_COLOR[c.state]} title={c.line}>
        <i style:background={STATE_COLOR[c.state]}></i>{STATE_LABEL[c.state]}{count(b.key) ? ` ${count(b.key)}` : ''}</span>{/if}
    </a>
  {/each}
</nav>

<style>
  .dash-nav { display: flex; flex-wrap: wrap; gap: 4px 6px; padding: 6px 20px; border-bottom: 1px solid var(--line);
              font-size: .85rem; }
  .dash-nav a { color: var(--muted); text-decoration: none; padding: 2px 8px; border-radius: 4px; white-space: nowrap; }
  .dash-nav a:hover { color: inherit; background: rgba(127, 127, 127, .12); }
  .dash-nav a.current { color: inherit; background: rgba(127, 127, 127, .18); font-weight: 600; }
  .badge { margin-left: 4px; font-size: .75rem; border: 1px solid; border-radius: 3px; padding: 0 4px; color: inherit; }
  .badge i { display: inline-block; width: .4375rem; height: 7px; border-radius: 2px; margin-right: 3px; vertical-align: 1px; }
  @media (max-width: 30em) { .dash-nav { padding: 6px 12px; } }
</style>
