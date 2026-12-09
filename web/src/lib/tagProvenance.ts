// Where a post's tags came from and how often the tagger and people disagreed on each (#250,
// api/routers/tag_provenance.py). One request per shown post, kept for the page's life: the marks beside tag names
// in the image screen and the image review read from here. View-only.
import { BASE } from '#lib/api.ts';

export type TagOrigin = 'human' | 'tagger' | 'source_author' | 'unknown';
export type DisagreementKind = 'tagger_added_person_said_no' | 'tagger_missed_person_added';
// n: releases that disagreed (a release's retries are rows, not more disagreements); rows: the view's rows.
export type TagDisagreement = { tag: string; kind: DisagreementKind | string; n: number; rows?: number; releases: number[]; last_at: string | null };
export type TagProvenance = {
  post_id: number;
  origins: Record<string, { origin: TagOrigin | string; unit: 'page' | 'work' | null }>;
  disagreements: { available: boolean; events: number; tags: TagDisagreement[] };
  // the tagger's character candidates the post does not carry as a tag (#403); absent from an older API
  candidates?: { tag: string; score: number | null; release_id: number | null }[];
};

// The label is always there (dashboard rule: colour never alone); the symbol only helps the eye.
export const ORIGIN: Record<string, { mark: string; label: string; tone: string }> = {
  human: { mark: '人', label: '人が付けた', tone: 'human' },
  tagger: { mark: '機', label: 'タガーが付けた', tone: 'tagger' },
  source_author: { mark: '作', label: '作品の作者・出典のタグ', tone: 'source' },
  unknown: { mark: '?', label: '出どころ不明 (記録前から付いていた)', tone: 'unknown' },
  // not a tag on the post: the tagger's character candidate (#238 — the tagger's characters move out of the tags)
  candidate: { mark: '候', label: 'キャラ候補 — タガーの推定・確定ではない', tone: 'candidate' },
};
export const UNIT: Record<string, string> = { work: '作品単位', page: 'ページ単位' };
// 0245 compares the person's final judgment (their pin, else their last operation) with each release's tagger row:
// a person's back-and-forth is folded, a script's bulk change is not a person.
export const KIND: Record<string, string> = {
  tagger_added_person_said_no: 'タガーが付けたが人は無いと判断',
  tagger_missed_person_added: 'タガーが付けず人が有ると判断',
};

const cache = new Map<number, Promise<TagProvenance | null>>();

// A reply without the expected shape (an older API, a proxy page) is no marks rather than a broken page: the review
// screen and the image screen read origins[tag] and disagreements.tags directly (#289).
function shaped(j: unknown): TagProvenance | null {
  const p = j as TagProvenance | null;
  return p && typeof p.origins === 'object' && p.origins !== null && Array.isArray(p.disagreements?.tags) ? p : null;
}

export function tagProvenance(postId: number, fetchFn: typeof fetch = fetch): Promise<TagProvenance | null> {
  let hit = cache.get(postId);
  if (!hit) {
    hit = fetchFn(`${BASE}/api/post/${postId}/tag-provenance`)
      .then(r => (r.ok ? r.json() : null))
      .then(shaped)
      .catch(() => null);
    cache.set(postId, hit);
    if (cache.size > 200) cache.delete(cache.keys().next().value!);
  }
  return hit;
}

/** One tag's disagreements, merged across kinds: total n and one line per kind. */
export function tagDisagreements(p: TagProvenance | null, tag: string): { n: number; lines: string[] } {
  const rows = p?.disagreements.tags.filter(t => t.tag === tag) ?? [];
  return {
    n: rows.reduce((s, r) => s + r.n, 0),
    lines: rows.map(r => `${KIND[r.kind] ?? r.kind} — ${r.n} release${r.releases.length ? ` (rel${r.releases.join(', rel')})` : ''}${r.last_at ? ` 最後 ${r.last_at.slice(0, 10)}` : ''}`),
  };
}

export function originText(p: TagProvenance | null, tag: string): { mark: string; label: string; tone: string } | null {
  const o = p?.origins[tag];
  if (!o) {
    // a tag the post does not carry may still be the tagger's candidate: say so, with its score and release
    const c = p?.candidates?.find(x => x.tag === tag);
    if (!c) return null;
    const detail = [c.score == null ? '' : `score ${c.score.toFixed(2)}`, c.release_id == null ? '' : `rel${c.release_id}`]
      .filter(Boolean).join('、');
    return { ...ORIGIN.candidate, label: detail ? `${ORIGIN.candidate.label} (${detail})` : ORIGIN.candidate.label };
  }
  const base = ORIGIN[o.origin] ?? ORIGIN.unknown;
  const unit = o.unit ? UNIT[o.unit] : '';
  return { ...base, label: unit ? `${base.label}・${unit}` : base.label };
}
