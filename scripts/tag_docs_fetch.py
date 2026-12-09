#!/usr/bin/env python3
"""Fetch the Danbooru docs page of the tags whose description is to be written (0280, docs/notes/tag-description-
provenance.md). The body is the only source a description may say anything from.

Targets, in this order (the lead 12-06: what the review and age screens show first): the age tags, the tags waiting for
answers (tagger_review_need), the tags a refill could offer next; then any tag whose current description is flagged.
A page fetched within --max-age days is not fetched again. One request per second; an empty page is looked up through
Danbooru's tag aliases. Nothing but tag_docs_source is written.

    scripts/tag_docs_fetch.py --limit 200
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DOCS = "https://danbooru.donmai.us/docs_pages/{}.json"
ALIAS = "https://danbooru.donmai.us/tag_aliases.json?search%5Bantecedent_name%5D={}&search%5Bstatus%5D=active"
AGENT = "kura-tag-docs/1.0"
TARGETS = """
WITH t AS (
    SELECT tag_id, 0 AS prio FROM age_tag
    UNION ALL SELECT tag_id, 1 FROM tagger_review_need
    UNION ALL SELECT tag_id, 3 FROM tag_description_current WHERE flagged)
SELECT DISTINCT ON (t.tag_id) t.tag_id, n.name, t.prio
FROM t JOIN tag_name n ON n.tag_id = t.tag_id AND n.ord = 0
LEFT JOIN tag_docs_source w ON w.tag_id = t.tag_id
WHERE w.tag_id IS NULL OR w.fetched_at < now() - make_interval(days => %(max_age)s)
ORDER BY t.tag_id, t.prio"""


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fetch(name, *, pause=1.0):
    """(page_name, url, body, version, updated_at) or None — the docs page, through an active alias when empty."""
    for page in (name, None):
        if page is None:
            time.sleep(pause)
            aliases = _get(ALIAS.format(urllib.parse.quote(name)))
            if not aliases:
                return None
            page = aliases[0]["consequent_name"]
        time.sleep(pause)
        try:
            doc = _get(DOCS.format(urllib.parse.quote(page)))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise
        body = (doc.get("body") or "").strip()
        if body and not doc.get("is_deleted"):
            return (page, f"https://danbooru.donmai.us/docs_pages/{urllib.parse.quote(page)}", body,
                    str(doc.get("id")) + ":" + str(doc.get("updated_at")), doc.get("updated_at"))
    return None


def main(argv=None) -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--limit", type=int, default=200)
    a.add_argument("--max-age", type=int, default=7, help="refetch pages older than this many days")
    a.add_argument("--extra", nargs="*", default=[], help="tag names to fetch as well")
    args = a.parse_args(argv)
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    conn = psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"))
    with conn.cursor() as cur:
        cur.execute(TARGETS, {"max_age": args.max_age})
        rows = sorted(cur.fetchall(), key=lambda r: r[2])[:args.limit]
        if args.extra:
            cur.execute("SELECT tag_id, name, 9 FROM tag_name WHERE ord = 0 AND name = ANY(%s)", (args.extra,))
            rows += cur.fetchall()
    got = missing = 0
    for tag_id, name, _ in rows:
        try:
            found = fetch(name)
        except Exception as e:  # noqa: BLE001 - one page's failure does not stop the batch
            print(json.dumps({"tag": name, "error": str(e)[:200]}), flush=True)
            continue
        if found is None:
            missing += 1
            print(json.dumps({"tag": name, "docs": None}), flush=True)
            continue
        page, url, body, version, updated = found
        with conn, conn.cursor() as cur:
            cur.execute("""INSERT INTO tag_docs_source (tag_id, page_name, source_url, body, docs_version, docs_updated_at,
                                                        body_sha256, fetched_at)
                           VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                           ON CONFLICT (tag_id) DO UPDATE SET page_name = EXCLUDED.page_name,
                               source_url = EXCLUDED.source_url, body = EXCLUDED.body,
                               docs_version = EXCLUDED.docs_version, docs_updated_at = EXCLUDED.docs_updated_at,
                               body_sha256 = EXCLUDED.body_sha256, fetched_at = now()""",
                        (tag_id, page, url, body, version, updated, hashlib.sha256(body.encode()).hexdigest()))
            # the source changed under a description made from it: that description is stale until written again
            cur.execute("""INSERT INTO tag_description_event (tag_id, kind, writer, checks)
                           SELECT %(t)s, 'stale', 'tag_docs_fetch', jsonb_build_object('was', e.source_sha256, 'now', %(h)s)
                           FROM (SELECT source_sha256 FROM tag_description_event WHERE tag_id = %(t)s AND kind = 'written'
                                 ORDER BY id DESC LIMIT 1) e
                           WHERE e.source_sha256 IS NOT NULL AND e.source_sha256 <> %(h)s""",
                        {"t": tag_id, "h": hashlib.sha256(body.encode()).hexdigest()})
        got += 1
    conn.close()
    print(json.dumps({"fetched": got, "no_docs": missing, "considered": len(rows)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
