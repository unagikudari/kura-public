// The dashboards' catalogue (owner 2026-12-05, #94: one entry in the top band, /dashboards is the index —
// docs/notes/dashboards-unification.md). What each area says about itself right now comes from
// GET /api/dashboards/summary under the same `key`; extension pages join from extensionNav.
import { extensionNav } from '#lib/extensions.ts';

export type Board = {
  key: string; title: string; href: string; what: string;
  /** on the new build (SvelteKit + DataTable + the nav strip); false = the old screen, moved one by one */
  current: boolean;
  /** an operations page rather than a dashboard */
  ops?: boolean;
};
export type Alarm = { signal: string; label: string; count: number; href: string };
export type CardState = { state: 'ok' | 'warn' | 'alarm' | 'unknown'; line: string; alarms: Alarm[]; ms: number };

const CORE: Board[] = [
  { key: 'slow_sql', title: '遅い SQL', href: '/dashboards/slow-sql', what: '40ms 目標・200ms 超はインシデント', current: true },
  { key: 'age', title: '年齢の確認', href: '/dashboards/age', what: 'owner が答える年齢の問い (1 枚ずつ・格子)', current: true },
  { key: 'tasks', title: 'タスク表', href: '/dashboards/tasks', what: '担当ごとの依頼と状態・原因の型', current: true },
  // the tagger's frame, nav strip, nodes, tags, 自動化・保留中・処理実績 and 設定 are on the new build (#94 steps 1-4)
  { key: 'tagger', title: 'タガー', href: '/tagger-dashboard', what: '学習・審査・ノード', current: true },
  { key: 'status', title: '稼働', href: '/status', what: '取り込みの量と拡張の作業の状態', current: true },
];

export const BOARDS: Board[] = [
  ...CORE,
  ...extensionNav.filter(n => !CORE.some(b => b.href === n.href)).map(n => ({
    // the extension's own key space: an operations page must not take a dashboard's summary key
    key: `ext:${n.href.replace(/^\//, '')}`, title: n.menuLabel ?? n.label, href: n.href,
    what: n.board?.what ?? '',
    current: n.board?.current ?? false, ops: n.board?.ops ?? false,
  })),
];

export const STATE_LABEL: Record<CardState['state'], string> = { ok: '正常', warn: '注意', alarm: '異常', unknown: '不明' };
export const STATE_COLOR: Record<CardState['state'], string> = {
  ok: '#2ea043', warn: '#d29922', alarm: '#da3633', unknown: '#6e7681',
};

/** Is this path one of the dashboards (for the header's single entry). */
export function onDashboards(path: string): boolean {
  return path === '/dashboards' || path.startsWith('/dashboards/') || BOARDS.some(b => path === b.href || path.startsWith(b.href + '/'));
}

let cached: { at: number; cards: Record<string, CardState> } | null = null;
/** The summary, shared by the nav strip and the index for 20 s in this tab. */
export async function loadSummary(fetchFn: typeof fetch = fetch): Promise<Record<string, CardState>> {
  if (cached && Date.now() - cached.at < 20_000) return cached.cards;
  const r = await fetchFn('/api/dashboards/summary', { cache: 'no-store', signal: AbortSignal.timeout(8000) });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  const doc = await r.json().catch(() => null);
  // an answer without cards (an older API, a test server) is an empty summary, never a broken page
  cached = { at: Date.now(), cards: doc && typeof doc.cards === 'object' && doc.cards ? doc.cards : {} };
  return cached.cards;
}
