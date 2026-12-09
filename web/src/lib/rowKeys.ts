// DataTable's row keys (kuralead 2026-12-05, #114): a key that two rows share used to stop the whole page with Svelte's
// each_key_duplicate (twice: the tagger node table and its activity table). Now the rows keep rendering — a repeated
// key gets an occurrence suffix for rendering — and the duplicates are named so the table can say so out loud.
export type Keyed<T> = { row: T; key: string | number; renderKey: string };

export function keyRows<T>(rows: readonly T[], key: (row: T) => string | number): { items: Keyed<T>[]; duplicates: (string | number)[] } {
  const seen = new Map<string, number>();
  const duplicates: (string | number)[] = [];
  const items = rows.map(row => {
    const k = key(row);
    const id = `${typeof k}:${k}`;
    const n = seen.get(id) ?? 0;
    seen.set(id, n + 1);
    if (n === 1) duplicates.push(k);
    return { row, key: k, renderKey: n ? `${id}#${n}` : id };
  });
  return { items, duplicates };
}
