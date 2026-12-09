#!/usr/bin/env python3
"""Create the WebP view for shown images, animations and PDF documents that have none (#309,
docs/notes/viewing-copy-guarantee.md). A document's view is its first page; opening it reads the original (originalUrl).

The upload path makes every image's view in the request (api/routers/upload.py); this is for the posts it never
reached (a view is neither a rendition nor post.data). The view is made from the retained original exactly as upload
makes it (api/services/media_materialize.py, recipe renditions.LEGACY_RECIPE["view"]), and only after the original
hashes to the post's own checksum (sha1): a file that holds other bytes is skipped and named, never shown.

Dry-run by default. --apply publishes the file, then attaches it and bumps post.version in one transaction that
re-reads the post FOR UPDATE. With --apply the run stops when kura-api answers slower than --max-api-ms (#309).
Requires normal DATABASE_URL and media configuration in environment.

    still_view_backfill.py                      # what would be made, and what is skipped and why
    still_view_backfill.py --apply --limit 1
    still_view_backfill.py --ids 468137,468142 --replace --apply   # remake view and thumb from a restored original
"""
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.services import files, renditions  # noqa: E402
from api.services.media_materialize import materialize_animation_bytes, materialize_image_bytes  # noqa: E402
from scripts.kura_http_key import install_api_key_opener  # noqa: E402  (the response-time guard reads kura-api with this node's key)
from scripts.video_view_backfill import api_ms  # noqa: E402

RECIPE = renditions.LEGACY_RECIPE["view"]
PDF_DPI = 150          # an A4 page is about 1240 x 1754 at 150 dpi: just over the 1600 cap, so the cap decides


def first_page(data: bytes) -> dict:
    """A PDF's first page as the same WebP an image gets (pdftoppm renders, materialize_image_bytes encodes)."""
    with tempfile.TemporaryDirectory(prefix="kura-pdf-") as tmp:
        src, out = Path(tmp) / "in.pdf", Path(tmp) / "page"
        src.write_bytes(data)
        subprocess.run(["pdftoppm", "-f", "1", "-l", "1", "-r", str(PDF_DPI), "-png", "-singlefile", str(src), str(out)],
                       check=True, capture_output=True, timeout=120)
        return materialize_image_bytes((Path(tmp) / "page.png").read_bytes())


MAKERS = {"image": materialize_image_bytes, "animation": materialize_animation_bytes, "document": first_page}
MISSING = '''SELECT p.id, p.type, p."mime-type", p.checksum FROM post p
    WHERE p.status = 'ok' AND p.data IS NULL
      AND (p.type IN ('image', 'animation') OR (p.type = 'document' AND p."mime-type" = 'application/pdf'))
      AND NOT EXISTS (SELECT 1 FROM post_rendition r WHERE r.post_id = p.id AND r.kind = 'view')
    ORDER BY p.id LIMIT %s'''
NAMED = '''SELECT p.id, p.type, p."mime-type", p.checksum FROM post p
    WHERE p.id = ANY(%s)          -- named on purpose: a duplicate is shown too; the checksum still decides
      AND (p.type IN ('image', 'animation') OR (p.type = 'document' AND p."mime-type" = 'application/pdf'))
    ORDER BY p.id'''


def prepare(row, apply, replace=False):
    """Read and check the original; with apply, make and publish the view. Returns what attach needs, or a skip."""
    pid, kind, mime, checksum = row
    try:
        data = files.content_path(pid, mime).read_bytes()
    except OSError as e:          # the original cannot be read now: skip, the alarm stays
        return {"post_id": pid, "action": "skipped", "reason": f"original_unreadable: {e.strerror or e}"}
    if not checksum or hashlib.sha1(data).hexdigest() != checksum:
        return {"post_id": pid, "action": "skipped", "reason": "original_checksum_mismatch"}
    try:
        made = MAKERS[kind](data)
        view = made["data"]
    except Exception as e:        # not a picture (an octet-stream typed as image): a question for a person, not a view
        return {"post_id": pid, "action": "skipped", "reason": f"not_decodable: {type(e).__name__}"}
    if not apply:
        return {"post_id": pid, "action": "would_attach", "view_bytes": len(view)}
    out = {"post_id": pid, "action": "made", "checksum": checksum, "stored": renditions.store(view)}
    if replace and made.get("thumbnail"):     # a restored original: its thumb was made from the wrong bytes too
        out["thumb"] = renditions.store(made["thumbnail"])
    return out


def attach(conn, prep, replace=False):
    if prep["action"] != "made":
        return prep
    pid, checksum, stored = prep["post_id"], prep["checksum"], prep["stored"]
    with conn, conn.cursor() as c:
        c.execute("SELECT checksum FROM post WHERE id = %s FOR UPDATE", (pid,))
        current = c.fetchone()
        if not current or current[0] != checksum:
            return {"post_id": pid, "action": "skipped", "reason": "identity_changed"}
        c.execute("SELECT 1 FROM post_rendition WHERE post_id = %s AND kind = 'view'", (pid,))
        if c.fetchone() and not replace:
            return {"post_id": pid, "action": "concurrent_view_preserved"}
        made = [("view", stored, RECIPE)] + ([("thumb", prep["thumb"], renditions.LEGACY_RECIPE["thumb"])] if prep.get("thumb") else [])
        for kind, obj_stored, recipe in made:
            obj, ref = renditions.attach_params(pid, kind, obj_stored, recipe)
            c.execute(renditions.psycopg(renditions.UPSERT_OBJECT), obj)
            c.execute(renditions.psycopg(renditions.ATTACH), ref)
        c.execute("UPDATE post SET version = version + 1 WHERE id = %s", (pid,))
    return {"post_id": pid, "action": "replaced" if replace else "attached", "view_sha256": stored.sha256.hex(),
            "view_bytes": stored.byte_size, "width": stored.width, "height": stored.height, "thumb": bool(prep.get("thumb"))}


def run(conn, apply=False, limit=None, guard=None, ids=None, replace=False):
    with conn.cursor() as c:
        if ids:
            c.execute(NAMED, (list(ids),))
        else:
            c.execute(MISSING, (limit or 10 ** 9,))
        rows = c.fetchall()
    conn.rollback()
    for row in rows:
        if guard is not None:
            stop = guard()
            if stop:
                yield {"action": "stopped", "reason": stop}
                return
        yield attach(conn, prepare(row, apply, replace), replace)


def main():
    import psycopg2
    install_api_key_opener()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, help="at most this many posts")
    ap.add_argument("--ids", help="comma-separated post ids: these posts, whether or not they have a view")
    ap.add_argument("--replace", action="store_true", help="with --ids: remake view and thumb (a restored original)")
    ap.add_argument("--api", default="http://127.0.0.1:8001/api/build",
                    help="a cheap kura-api route; with --apply the run stops when it answers slower than --max-api-ms")
    ap.add_argument("--max-api-ms", type=float, default=40.0)
    a = ap.parse_args()
    guard = None
    if a.apply:
        def guard():
            ms = api_ms(a.api)
            return f"kura-api answered in {ms:.0f} ms (over {a.max_api_ms:.0f})" if ms > a.max_api_ms else None
    conn = psycopg2.connect(os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://"))
    try:
        ids = sorted({int(x) for x in a.ids.split(",") if x.strip()}) if a.ids else None
        if a.replace and not ids:
            ap.error("--replace needs --ids")
        for result in run(conn, a.apply, a.limit, guard, ids, a.replace):
            print(json.dumps(result), flush=True)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
