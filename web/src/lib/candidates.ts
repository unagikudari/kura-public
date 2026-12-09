// The search's 「キャラ候補も含める」 switch (#403, docs/notes/search-character-candidates.md §2; owner 12-06
// 『Include, mark them』): on unless the person turned it off. Kept in a cookie like safe mode, so the grid, the
// post viewer's stream and its index all read the same set. The API's own default stays off — this is for looking.
export const CAND_COOKIE = 'kura_cand';
export const candidatesFrom = (cookie: string | null | undefined): boolean => cookie !== '0';
export const candParam = (on: boolean): string => (on ? '&candidates=1' : '');
