<script lang="ts">
  // Slow SQL on the new build (owner 2026-12-05, #94 pilot): the slow-query watch's table (SlowQueries, DataTable) as
  // its own full-width page under the index, instead of a section inside the tagger dashboard.
  import Header from '#lib/components/Header.svelte';
  import DashboardNav from '#lib/components/DashboardNav.svelte';
  import SlowQueries from '#lib/components/SlowQueries.svelte';
</script>

<svelte:head><title>遅い SQL — Kura</title></svelte:head>

<Header showSearch={false} />
<DashboardNav />
<main class="slow">
  <h1>遅い SQL</h1>
  <p class="lead">応答は 40ms が目標、200ms 超はインシデント。primary の DB を 10 分ごとに測った各文の平均と、画面が 200ms 超かかった要求。</p>
  <SlowQueries />
</main>

<style>
  .slow { padding: 0 20px 24px; }
  h1 { font-size: 1.25rem; margin: 16px 0 4px; }
  .lead { margin: 0 0 12px; color: var(--muted); font-size: .85rem; }
  @media (max-width: 30em) { .slow { padding: 0 12px 16px; } }
</style>
