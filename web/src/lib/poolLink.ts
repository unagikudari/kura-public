/** /pool/<id> (owner 2026-12-02 「url が不自然」): the shape people guess from /post/<id> and /api/pool/<id>.
 * A pool is shown by the grid's pool query, so the path forwards there; anything that is not a pool id is
 * not a pool link and stays a 404. */
export function poolLinkTarget(id: string): string | null {
  return /^[1-9][0-9]{0,17}$/.test(id) ? `/?q=pool:${id}` : null;
}
