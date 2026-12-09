/** Reject inconsistent pages before publishing sparse cache positions. */
export function assertCompletePage(page: { total: number; results: { id: number }[] }, offset: number, limit: number) {
  if (!Number.isSafeInteger(page.total) || page.total < 0 || !Array.isArray(page.results)
      || page.results.length !== Math.min(limit, Math.max(0, page.total - offset))
      || page.results.some(row => !row || !Number.isSafeInteger(row.id) || row.id <= 0)
      || new Set(page.results.map(row => row.id)).size !== page.results.length) {
    throw new Error('一覧の件数または識別子が一致しません。再取得してください。');
  }
}

/**
 * Where each held post sits, and which state of the listing its row was fetched from.
 *
 * The listing can move under the reader: an edit changes a post's last-edit order or whether
 * it matches the search (owner 2026-11-29: a tag edited, then scrolling, showed the 500 page).
 * A page fetched after that is shifted against the rows held from before, and placing it by
 * offset put one post at two indexes, which the keyed grid refuses (each_key_duplicate).
 */
export type HeldRows = Map<number, { i: number; gen: number }>;
type Row = { id: number };
type Rows<T> = { [i: number]: T | null; length: number };

/** Index rows that all come from one state of the listing. */
export function holdRows<T extends Row>(rows: readonly (T | null)[], gen: number): HeldRows {
  const held: HeldRows = new Map();
  rows.forEach((row, i) => { if (row) held.set(row.id, { i, gen }); });
  return held;
}

/** The page does not line up with the rows held from the same listing state: its total
 *  differs, or a post on it is held at another index. Rows of older states never count. */
export function pageShifted(held: HeldRows, gen: number, total: number,
                            page: { total: number; results: Row[] }, offset: number): boolean {
  if (page.total !== total) return true;
  return page.results.some((row, k) => {
    const at = held.get(row.id);
    return at !== undefined && at.gen === gen && at.i !== offset + k;
  });
}

/** Whether every row of [offset, offset+limit) is held from listing state `gen`. */
export function chunkCurrent<T extends Row>(rows: Rows<T>, held: HeldRows, gen: number,
                                            offset: number, limit: number, total: number): boolean {
  const end = Math.min(offset + limit, total);
  for (let i = offset; i < end; i++) {
    const row = rows[i];
    if (!row || held.get(row.id)?.gen !== gen) return false;
  }
  return end > offset;
}

/** Place a page of listing state `gen`, one index per post: the same post held elsewhere
 *  (from an older state) is cleared, and the row it replaces stops being held there. */
export function placePage<T extends Row>(rows: Rows<T>, held: HeldRows, gen: number,
                                         results: T[], offset: number) {
  results.forEach((row, k) => {
    const i = offset + k;
    const before = held.get(row.id);
    if (before && before.i !== i && rows[before.i]?.id === row.id) rows[before.i] = null;
    const occupant = rows[i];
    if (occupant && occupant.id !== row.id && held.get(occupant.id)?.i === i) held.delete(occupant.id);
    rows[i] = row;
    held.set(row.id, { i, gen });
  });
}
