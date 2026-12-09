<script lang="ts">
  import { poll } from '#lib/poll.ts';
  // The way into the age check from every screen (owner 12-06: 「どこが該当ページなのか」): the waiting count, hidden at 0.
  // One small count (GET /api/age/waiting) when a page opens and every 5 minutes; a failed read just hides it.
  import { onMount } from 'svelte';
  import { page } from '$app/state';
  import { BASE } from '#lib/api.ts';
  import { currentUser } from '#lib/stores.ts';
  import { t } from '#lib/i18n/index.ts';
  const m = t();
  let pending = $state(0);
  async function load() {
    if (!$currentUser) { pending = 0; return; }
    try {
      const r = await fetch(`${BASE}/api/age/waiting`, { cache: 'no-store', signal: AbortSignal.timeout(8000) });
      pending = r.ok ? Number((await r.json()).pending) || 0 : 0;
    } catch { pending = 0; }
  }
  onMount(() => poll(load, 300_000));
  $effect(() => { void $currentUser; void load(); });   // the user arrives after the first frame
  // answering on the age page lowers the count: read again when leaving it
  let was = '';
  $effect(() => { const p = page.url.pathname; if (was === '/dashboards/age' && p !== was) void load(); was = p; });
</script>

{#if pending > 0 && page.url.pathname !== '/dashboards/age'}
  <a class="age-entry" href="/dashboards/age" data-age-entry>{m.header.ageWaiting(pending)}</a>
{/if}

<style>
  .age-entry { display: inline-flex; align-items: center; min-height: 2.25rem; padding: 0 .6rem; border-radius: 999px;
               border: 1px solid #d29922; color: #f2cc60; font-size: .85rem; font-weight: 600; white-space: nowrap;
               text-decoration: none; flex: 0 0 auto; }
  .age-entry:hover, .age-entry:focus-visible { background: #d2992226; }
</style>
