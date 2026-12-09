// Words for the owner's age check (#194). The owner answers 『子どもではない』, never an age.
import type { AgeAnswer, AgeState } from '#lib/api.ts';

export const AGE_STATE: Record<Exclude<AgeState, null>, { label: string; tone: 'warn' | 'bad' | 'good' | 'muted' }> = {
  pending: { label: '年齢: 確認待ち', tone: 'warn' },
  child: { label: '年齢: 子ども', tone: 'bad' },
  not_child: { label: '年齢: 子どもではない', tone: 'good' },
  unknown: { label: '年齢: 分からない', tone: 'muted' },
};
export const AGE_ANSWERS: { value: AgeAnswer; label: string; key: string }[] = [
  { value: 'child', label: '子ども', key: '1' },
  { value: 'not_child', label: '子どもではない', key: '2' },
  { value: 'unknown', label: '分からない', key: '3' },
];
export const AGE_REASON: Record<string, string> = {
  youth_tag: 'youth 系のタグ', tagger_youth_tag: 'タガーの youth タグ (推定)', age_doubt: '絵を見て迷った', character_guess: '原作で未成年かもしれないキャラ',
  judge_flag: 'judge の判定', migrated: '前の一覧・判定セットから',
};
export const DOUBT_KIND: Record<string, string> = {
  face: '顔', body_without_secondary_sex_characteristics: '二次性徴の無い体', clothes_or_belongings: '服・持ち物', context: '文脈',
};
export function evidenceText(reason: string, ev: Record<string, unknown>): string {
  const parts: string[] = [];
  if (reason === 'age_doubt' && typeof ev.kind === 'string') parts.push(DOUBT_KIND[ev.kind] ?? ev.kind);
  // tag-like lists arrive as arrays or as their printed form ("['a', 'b']")
  for (const [k, label] of [['tags', ''], ['character_tags', 'キャラ: '], ['loras', 'LoRA: ']] as const) {
    const names = list(ev[k]);
    if (names.length) parts.push(label + names.join(', '));
  }
  for (const k of ['where', 'from', 'judge', 'review_set', 'canon', 'source']) if (typeof ev[k] === 'string') parts.push(String(ev[k]));
  return parts.join(' · ');
}
function list(v: unknown): string[] {
  if (Array.isArray(v)) return v.map(String);
  if (typeof v !== 'string' || !v.trim()) return [];
  const m = v.trim().match(/^\[(.*)\]$/s);
  return m ? m[1].split(',').map(x => x.trim().replace(/^['"]|['"]$/g, '')).filter(Boolean) : [v.trim()];
}
