"""Bounded representative image selection for tag catalog pages.

Once scripts/tag_representative_refresh.py has completed a full pass, the candidates come from tag_representative
(0252, #255) and only their visibility is checked here. Before that, and on a replica (the table is canonical-only),
each page searches as it always did."""
from sqlalchemy import text

from api.services.pool_visibility import post_visible_sql

CANDIDATE_SCAN_LIMIT = 96
COLOR_CHOICES = 12


def _pick(tag_ids: list[int], candidates: dict[int, tuple[list[int], int | None]]) -> dict[int, int]:
    """One post per tag, avoiding a post another tag on the page already shows when the tag has another colour one."""
    used: set[int] = set()
    result: dict[int, int] = {}
    for tid in tag_ids:
        colors, fallback = candidates.get(tid, ([], None))
        pick = next((pid for pid in colors if pid not in used), None)
        if pick is None:
            pick = colors[0] if colors else fallback
        if pick is not None:
            result[tid] = pick
            used.add(pick)
    return result


# Databases whose full pass has completed, by engine URL. A completed pass does not come undone, so once seen a worker
# stops asking that database; keyed by URL so one process reading two databases (tests) never carries it across.
_filled: set[str] = set()


def _db_key(db) -> str | None:
    bind = getattr(db, "bind", None)
    return str(getattr(bind, "url", "")) or None


async def _ready(db) -> bool:
    key = _db_key(db)
    if key is not None and key in _filled:
        return True
    # two statements: on a replica the table does not exist, and a statement naming it would fail to plan
    if not (await db.execute(text("SELECT to_regclass('public.tag_representative_pass') IS NOT NULL"))).scalar():
        return False
    done = (await db.execute(text(
        "SELECT completed_at IS NOT NULL FROM tag_representative_pass WHERE id = 1"))).scalar() is True
    if done and key is not None:
        _filled.add(key)
    return done


async def _stored(db, tag_ids: list[int]) -> dict[int, tuple[list[int], int | None]] | None:
    """Candidates from tag_representative, visible ones only; None while the table is absent or not yet filled."""
    if not await _ready(db):
        return None
    rows = (await db.execute(text(
        "SELECT tag_id, post_ids, colored FROM tag_representative WHERE tag_id = ANY(CAST(:ids AS int[]))"),
        {"ids": tag_ids})).all()
    every = sorted({pid for _, pids, _ in rows for pid in pids})
    visible = {r[0] for r in await db.execute(text(
        f"SELECT p.id FROM post p WHERE p.id = ANY(CAST(:ids AS int[])) AND p.status = 'ok' "
        f"AND {post_visible_sql('p.id')}"), {"ids": every})} if every else set()
    out: dict[int, tuple[list[int], int | None]] = {}
    for tid, pids, colored in rows:
        shown = [pid for pid in pids if pid in visible]
        out[tid] = (shown, None) if colored else ([], shown[0] if shown else None)
    return out


async def _searched(db, tag_ids: list[int]) -> dict[int, tuple[list[int], int | None]]:
    rows = (await db.execute(text(f'''
        SELECT u.id,
          ARRAY(SELECT p.id FROM (
              SELECT pt.post_id FROM post_tag pt WHERE pt.tag_id=u.id
              ORDER BY pt.post_id LIMIT :scan
            ) sample JOIN post p ON p.id=sample.post_id
            WHERE p.status='ok' AND {post_visible_sql("p.id")}
              AND NOT EXISTS (SELECT 1 FROM post_tag x JOIN tag_name n ON n.tag_id=x.tag_id
                              WHERE x.post_id=p.id AND n.name IN ('monochrome','greyscale','comic'))
            ORDER BY p.id LIMIT :colors),
          (SELECT pt.post_id FROM post_tag pt JOIN post p ON p.id=pt.post_id
            WHERE pt.tag_id=u.id AND p.status='ok' AND {post_visible_sql("p.id")}
            ORDER BY pt.post_id LIMIT 1)
        FROM unnest(CAST(:ids AS int[])) AS u(id)
    '''), {'ids': tag_ids, 'scan': CANDIDATE_SCAN_LIMIT, 'colors': COLOR_CHOICES})).all()
    return {tid: (list(colors or []), fallback) for tid, colors, fallback in rows}


async def representatives(db, tag_ids: list[int]) -> dict[int, int]:
    if not tag_ids:
        return {}
    candidates = await _stored(db, tag_ids)
    if candidates is None:
        candidates = await _searched(db, tag_ids)
    return _pick(tag_ids, candidates)
