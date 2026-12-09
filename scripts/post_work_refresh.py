#!/usr/bin/env python3
"""Keep collections and works (0260, #284, docs/notes/post-work.md rev3).

    scripts/post_work_refresh.py           the posts queued in post_work_dirty (a timer runs it every 5 minutes)
    scripts/post_work_refresh.py --full    every post; reports how many posts' work or group differed (drift)

Each post's keys (post_link) are rebuilt from the tables they come from; the components touching the changed posts are
then recounted — work-level keys and each collection's members join a work, and the top-level collections (a mega sub
folder counts as its share) join a group, the unit training splits by. A work whose posts carry at most one artist tag
is single_author; otherwise unknown_split (per-page authors are not known from the tags: 0 of 149 multi-artist
galleries had one artist per page, 12-06). A collection's author is set only from a declaration
(discord_channel_author), never inferred.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api import site_rules  # noqa: E402

NOT_WORK_SCOPES = ("creator", "collection")      # author, search and curated pools are not collections of a work
SELF_MADE_SOURCE = r"^(comfyui|kura:.*comfy)"    # self-made images group by generation batch, not by this text
BATCH = 5000                                      # dirty posts per pass


def keys_sql(scope: str) -> str:
    """(post_id, kind, key) for the posts in `scope` (a SQL condition on p.id, or 'true' for all)."""
    return f"""
    WITH p AS (SELECT id, source, sha256, duplicate_of, grab_item_id FROM post p WHERE {scope})
    SELECT pp.post_id, CASE WHEN u.url LIKE 'mega:%' THEN 'mega_folder' ELSE 'pool' END,
           CASE WHEN u.url LIKE 'mega:%' THEN substring(u.url from '^mega:(.*)$') ELSE pp.pool_id::text END
      FROM pool_post pp JOIN p ON p.id = pp.post_id
      LEFT JOIN pool_url u ON u.pool_id = pp.pool_id AND u.is_primary
     WHERE pp.pool_id <> ALL(CAST(:not_work_pools AS int[]))
    UNION ALL
    SELECT p.id, 'source', p.source FROM p
     WHERE p.source IS NOT NULL AND p.source <> '' AND p.source !~* '{SELF_MADE_SOURCE}'
       -- q.source <> '' restates ix_post_source's own condition, so the probe can use that partial index; without
       -- it the planner read every post (1.6 M rows, 5.8 s of the 6.3 s for 2,000 posts — #432, EXPLAIN 12-06)
       AND EXISTS (SELECT 1 FROM post q WHERE q.source = p.source AND q.source IS NOT NULL AND q.source <> ''
                   AND q.id <> p.id)
    UNION ALL
    SELECT p.id, 'acquired_item', p.grab_item_id::text FROM p
     WHERE p.grab_item_id IS NOT NULL AND EXISTS (SELECT 1 FROM post q WHERE q.grab_item_id = p.grab_item_id AND q.id <> p.id)
    UNION ALL
    SELECT p.id, 'same_bytes', encode(p.sha256, 'hex') FROM p
     WHERE p.sha256 IS NOT NULL AND octet_length(p.sha256) > 0
       AND EXISTS (SELECT 1 FROM post q WHERE q.sha256 = p.sha256 AND q.id <> p.id)
    UNION ALL
    SELECT p.id, 'duplicate', p.duplicate_of::text FROM p WHERE p.duplicate_of IS NOT NULL
    UNION ALL
    SELECT p.id, 'duplicate', p.id::text FROM p WHERE EXISTS (SELECT 1 FROM post q WHERE q.duplicate_of = p.id)
    UNION ALL
    SELECT p.id, 'censor_pair', least(c.censored_post_id, c.uncensored_post_id)::text
      FROM censor_pair c JOIN p ON p.id IN (c.censored_post_id, c.uncensored_post_id) WHERE c.confirmed
    UNION ALL
    SELECT p.id, 'derived_from', coalesce(g.derived_from, g.post_id)::text
      FROM post_generation g JOIN p ON p.id = g.post_id
     WHERE g.derived_from IS NOT NULL OR EXISTS (SELECT 1 FROM post_generation d WHERE d.derived_from = g.post_id)
    UNION ALL
    SELECT p.id, 'generation_batch', g.batch FROM post_generation g JOIN p ON p.id = g.post_id WHERE g.batch IS NOT NULL
    """


def mega_parents(key: str) -> list[str]:
    """'share/a/b' -> ['share/a', 'share'] (nearest first)."""
    parts = key.split("/")
    return ["/".join(parts[:i]) for i in range(len(parts) - 1, 0, -1)]


def top_key(kind: str, key: str) -> tuple[str, str]:
    """The top-level collection a key belongs to: a mega sub folder counts as its share."""
    return (kind, key.split("/")[0]) if kind == "mega_folder" else (kind, key)


class _Union:
    def __init__(self):
        self.parent: dict = {}

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parent[max(a, b, key=repr)] = min(a, b, key=repr)


def assign(links) -> dict[int, tuple[int, int]]:
    """{post_id: (work_id, group_id)} for the posts in `links` [(post_id, kind, key)].

    work: posts joined by a work-level key or by sharing a collection (each collection is one work unless per-page
    authors are known — they are not, so never split here). group: the same, with each mega sub folder read as its
    share. Ids are the smallest post id of each component."""
    work, group = _Union(), _Union()
    for post_id, kind, key in links:
        node = ("p", post_id)
        work.join(node, ("k", kind, key))
        group.join(node, ("k",) + top_key(kind, key))
    members_w, members_g = defaultdict(list), defaultdict(list)
    posts = {p for p, _, _ in links}
    for p in posts:
        members_w[work.find(("p", p))].append(p)
        members_g[group.find(("p", p))].append(p)
    work_id = {p: min(ms) for ms in members_w.values() for p in ms}
    group_id = {p: min(ms) for ms in members_g.values() for p in ms}
    return {p: (work_id[p], group_id[p]) for p in posts}


def splits(assigned: dict[int, tuple[int, int]], artists: dict[int, set]) -> dict[int, tuple[str, int, int]]:
    """{work_id: (split, group_id, size)}: single_author when the work's posts carry at most one artist tag."""
    by_work = defaultdict(list)
    for p, (w, _g) in assigned.items():
        by_work[w].append(p)
    out = {}
    for w, ps in by_work.items():
        names = set().union(*(artists.get(p, set()) for p in ps))
        out[w] = ("single_author" if len(names) <= 1 else "unknown_split", assigned[ps[0]][1], len(ps))
    return out


async def _not_work_pools(db) -> list[int]:
    from sqlalchemy import text
    from api import site_rules
    rows = (await db.execute(text("SELECT pool_id, url FROM pool_url WHERE is_primary"))).all()
    return sorted(pid for pid, url in rows
                  if url.startswith("manual:pool/") or site_rules.scope(url) in NOT_WORK_SCOPES)


async def _keys(db, scope: str, params: dict, not_work: list[int]) -> list[tuple[int, str, str]]:
    from sqlalchemy import text
    rows = await db.execute(text(keys_sql(scope)), {**params, "not_work_pools": not_work})
    return sorted({(int(p), k, str(v)) for p, k, v in rows if v is not None})


async def _artists(db, post_ids: list[int]) -> dict[int, set]:
    from sqlalchemy import text
    out = defaultdict(set)
    for i in range(0, len(post_ids), 50000):
        part = post_ids[i:i + 50000]
        for p, t in await db.execute(text(
                "SELECT pt.post_id, pt.tag_id FROM post_tag pt JOIN tag tg ON tg.id = pt.tag_id "
                "JOIN tag_category c ON c.id = tg.category_id AND c.name = 'artist' "
                "WHERE pt.post_id = ANY(CAST(:ids AS int[]))"), {"ids": part}):
            out[int(p)].add(int(t))
    return out


async def _component(db, seeds: set[int]) -> tuple[list[tuple[int, str, str]], set[int]]:
    """Every post_link row reachable from the seed posts through shared keys (a mega folder reaches its whole share),
    plus the seeds' old works and groups (so a split is seen)."""
    from sqlalchemy import text
    seen_posts, seen_keys, rows = set(), set(), []
    frontier = set(seeds)
    old = await db.execute(text("SELECT post_id FROM post_work WHERE group_id IN "
                                "(SELECT group_id FROM post_work WHERE post_id = ANY(CAST(:ids AS int[])))"),
                           {"ids": sorted(seeds)})
    frontier |= {int(p) for (p,) in old}
    while frontier:
        batch = sorted(frontier - seen_posts)
        seen_posts |= set(batch)
        frontier = set()
        if not batch:
            break
        got = (await db.execute(text("SELECT post_id, kind, key FROM post_link WHERE post_id = ANY(CAST(:ids AS int[]))"),
                                {"ids": batch})).all()
        rows += [(int(p), k, v) for p, k, v in got]
        new_keys = {top_key(k, v) for _, k, v in got} - seen_keys
        seen_keys |= new_keys
        for kind, key in new_keys:
            cond = ("kind = 'mega_folder' AND (key = :key OR left(key, length(:key) + 1) = :key || '/')"
                    if kind == "mega_folder" else "kind = :kind AND key = :key")
            for (p,) in await db.execute(text(f"SELECT post_id FROM post_link WHERE {cond}"), {"kind": kind, "key": key}):
                if int(p) not in seen_posts:
                    frontier.add(int(p))
    return sorted(set(rows)), seen_posts


async def _write(db, posts: set[int], links_for_posts, assigned, works) -> None:
    """Replace post_work / work / collection membership for `posts`."""
    from sqlalchemy import text
    ids = sorted(posts)
    old_works = [int(w) for (w,) in await db.execute(
        text("SELECT DISTINCT work_id FROM post_work WHERE post_id = ANY(CAST(:ids AS int[]))"), {"ids": ids})]
    await db.execute(text("DELETE FROM post_work WHERE post_id = ANY(CAST(:ids AS int[]))"), {"ids": ids})
    await db.execute(text("DELETE FROM work WHERE id = ANY(CAST(:ids AS int[])) "
                          "AND NOT EXISTS (SELECT 1 FROM post_work pw WHERE pw.work_id = work.id)"), {"ids": old_works})
    if assigned:
        await _insert(db, "INSERT INTO post_work (post_id, work_id, group_id) "
                          "SELECT x.p, x.w, x.g FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(p int, w int, g int)",
                      [{"p": p, "w": w, "g": g} for p, (w, g) in assigned.items()])
    if works:
        await _insert(db, "INSERT INTO work AS w (id, split, group_id, size, updated_at) "
                          "SELECT x.i, x.s, x.g, x.n, now() FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(i int, s text, g int, n int) "
                          "ON CONFLICT (id) DO UPDATE SET split = EXCLUDED.split, group_id = EXCLUDED.group_id, "
                          "size = EXCLUDED.size, updated_at = now() WHERE (w.split, w.group_id, w.size) "
                          "IS DISTINCT FROM (EXCLUDED.split, EXCLUDED.group_id, EXCLUDED.size)",
                      [{"i": w, "s": sp, "g": g, "n": n} for w, (sp, g, n) in works.items()])
    # collections: one row per collection-level key (mega parents included), memberships of these posts
    coll_links = [(p, k, v) for p, k, v in links_for_posts if k in COLLECTION_KINDS]
    keys = {(k, v) for _, k, v in coll_links}
    for k, v in list(keys):
        if k == "mega_folder":
            keys |= {(k, parent) for parent in mega_parents(v)}
    if keys:
        await _insert(db, "INSERT INTO collection (kind, key) SELECT x.k, x.v "
                          "FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(k text, v text) ON CONFLICT (kind, key) DO NOTHING",
                      [{"k": k, "v": v} for k, v in sorted(keys)])
        await db.execute(text(
            "UPDATE collection c SET parent_id = p.id FROM collection p WHERE c.kind = 'mega_folder' AND p.kind = 'mega_folder' "
            "AND c.key LIKE '%/%' AND p.key = regexp_replace(c.key, '/[^/]*$', '') AND c.parent_id IS DISTINCT FROM p.id"))
    await db.execute(text("DELETE FROM post_collection WHERE post_id = ANY(CAST(:ids AS int[]))"), {"ids": ids})
    if coll_links:
        await _insert(db, "INSERT INTO post_collection (post_id, collection_id) SELECT DISTINCT x.p, c.id "
                          "FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(p int, k text, v text) "
                          "JOIN collection c ON c.kind = x.k AND c.key = x.v ON CONFLICT DO NOTHING",
                      [{"p": p, "k": k, "v": v} for p, k, v in coll_links])


COLLECTION_KINDS = ("pool", "source", "acquired_item", "mega_folder", "generation_batch")
CHUNK = 50000
LINK_INSERT = ("INSERT INTO post_link (post_id, kind, key) SELECT x.p, x.k, x.v "
               "FROM jsonb_to_recordset(CAST(:rows AS jsonb)) AS x(p int, k text, v text)")


async def _insert(db, sql: str, rows: list[dict]) -> None:
    """Run an INSERT … FROM jsonb_to_recordset(:rows) in chunks, so a full pass never sends one huge parameter."""
    from sqlalchemy import text
    for i in range(0, len(rows), CHUNK):
        await db.execute(text(sql), {"rows": json.dumps(rows[i:i + CHUNK])})


async def _declared_authors(db) -> None:
    """collection.author_tag_id from discord_channel_author: mega folders posted in a declared channel, and a pool that is
    a declared channel."""
    from sqlalchemy import text
    await db.execute(text("""
        UPDATE collection c SET author_tag_id = a.author_tag_id
          FROM mega_folder_origin m
          JOIN discord_channel_author a ON a.channel_id = substring(m.message_url from 'channels/[0-9]+/([0-9]+)/')
         WHERE c.kind = 'mega_folder' AND split_part(c.key, '/', 1) = m.folder_id
           AND c.author_tag_id IS DISTINCT FROM a.author_tag_id"""))
    # a pool that is a declared channel itself (owner 12-06: an author's own channel server, its channels are pools)
    await db.execute(text("""
        UPDATE collection c SET author_tag_id = a.author_tag_id
          FROM pool_url u
          JOIN discord_channel_author a ON a.channel_id = substring(u.url from :chan_pat)
         WHERE c.kind = 'pool' AND c.key = u.pool_id::text AND u.is_primary
           AND c.author_tag_id IS DISTINCT FROM a.author_tag_id"""),
        {"chan_pat": site_rules.pool_channel_regex()})


async def run(db, *, full: bool = False, batch: int = BATCH) -> dict:
    from sqlalchemy import text
    not_work = await _not_work_pools(db)
    if full:
        links = await _keys(db, "true", {}, not_work)
        await db.execute(text("DELETE FROM post_link"))
        if links:
            await _insert(db, LINK_INSERT, [{"p": p, "k": k, "v": v} for p, k, v in links])
        assigned = assign(links)
        before = {int(p): (int(w), int(g)) for p, w, g in await db.execute(text("SELECT post_id, work_id, group_id FROM post_work"))}
        drift = sum(1 for p in set(before) | set(assigned) if before.get(p) != assigned.get(p))
        works = splits(assigned, await _artists(db, sorted(assigned)))
        await db.execute(text("DELETE FROM post_work"))
        await db.execute(text("DELETE FROM work"))
        await db.execute(text("DELETE FROM post_collection"))
        await _write(db, set(assigned), links, assigned, works)
        await _declared_authors(db)
        await db.execute(text("DELETE FROM post_work_dirty"))
        await db.execute(text("UPDATE work_pass SET completed_at = now(), works = :w, groups = :g, drift = :d WHERE id = 1"),
                         {"w": len(works), "g": len({g for _, g in assigned.values()}), "d": drift})
        await db.commit()
        return {"full": True, "posts": len(assigned), "works": len(works),
                "groups": len({g for _, g in assigned.values()}), "drift": drift}
    done = 0
    while True:
        dirty = [int(p) for (p,) in await db.execute(text(
            "SELECT post_id FROM post_work_dirty ORDER BY at, post_id LIMIT :n FOR UPDATE SKIP LOCKED"), {"n": batch})]
        if not dirty:
            break
        fresh = await _keys(db, "p.id = ANY(CAST(:ids AS int[]))", {"ids": dirty}, not_work)
        await db.execute(text("DELETE FROM post_link WHERE post_id = ANY(CAST(:ids AS int[]))"), {"ids": dirty})
        if fresh:
            await _insert(db, LINK_INSERT, [{"p": p, "k": k, "v": v} for p, k, v in fresh])
        links, posts = await _component(db, set(dirty))
        assigned = assign(links)
        works = splits(assigned, await _artists(db, sorted(assigned)))
        await _write(db, posts | set(dirty), links, assigned, works)
        await db.execute(text("DELETE FROM post_work_dirty WHERE post_id = ANY(CAST(:ids AS int[]))"), {"ids": dirty})
        await db.commit()
        done += len(dirty)
    await _declared_authors(db)
    await db.commit()
    return {"full": False, "dirty": done}


async def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--full", action="store_true")
    args = a.parse_args(argv)
    from sqlalchemy import text
    from api.db.session import async_session
    started = time.monotonic()
    async with async_session() as db:
        await db.execute(text("SET statement_timeout = '600s'" if args.full else "SET statement_timeout = '60s'"))
        await db.execute(text("SET lock_timeout = '2s'"))
        result = await run(db, full=args.full)
    result["s"] = round(time.monotonic() - started, 1)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
