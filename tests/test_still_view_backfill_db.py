"""#309 on the real schema: still_view_backfill makes the view of a shown image whose original hashes to its checksum,
and skips — naming why — an original that holds other bytes (a re-import wrote another post's file), one that is not a
picture, one that cannot be read, and a post that already has its copy; a PDF document gets its first page."""
import hashlib
import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from full_schema import ROOT, cluster, load  # noqa: E402


@pytest.fixture(scope="module")
def db_url():
    with cluster() as (home, port):
        url = load(home, port)
        run = subprocess.run([sys.executable, "-m", "alembic", "-c", "alembic.ini", "upgrade", "head"], cwd=ROOT,
                             env={**os.environ, "DATABASE_URL": url, "KURA_MIGRATE_SESSION_AUTHORIZATION": "kura"},
                             capture_output=True, text=True, timeout=900)
        assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
        yield url


def _png(colour):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (40, 30), colour).save(b, "PNG")
    return b.getvalue()


def _pdf():
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (595, 842), "white").save(b, "PDF", resolution=72)
    return b.getvalue()


def test_views_only_from_the_posts_own_original(db_url, tmp_path, monkeypatch):
    import psycopg2
    spec = importlib.util.spec_from_file_location("svb", ROOT / "scripts" / "still_view_backfill.py")
    svb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(svb)
    from api.services import files, renditions

    own, other, junk = _png("red"), _png("blue"), b"\x00not a picture\x00" * 8
    pdf = _pdf()
    originals = {1: own, 2: other, 3: junk, 7: pdf, 8: junk}          # 2's file holds other bytes; 4 has no file; 5 has data
    for pid, data in originals.items():
        (tmp_path / f"{pid}.orig").write_bytes(data)
    monkeypatch.setattr(files, "content_path", lambda pid, mime: tmp_path / f"{pid}.orig")
    monkeypatch.setattr(renditions, "ROOT", tmp_path / "renditions")
    sha1 = lambda b: hashlib.sha1(b).hexdigest()  # noqa: E731

    conn = psycopg2.connect(db_url.replace("postgresql+asyncpg://", "postgresql://"))
    try:
        with conn, conn.cursor() as c:
            c.execute("""INSERT INTO post(id,version,creation_time,safety,type,checksum,file_size,status,flags,
                "mime-type",data) VALUES
                (1,1,now(),'safe','image',%s,10,'ok','','image/png',NULL),
                (2,1,now(),'safe','image',%s,10,'ok','','image/png',NULL),
                (3,1,now(),'safe','image',%s,10,'ok','','application/octet-stream',NULL),
                (4,1,now(),'safe','image','c4',10,'ok','','image/png',NULL),
                (5,1,now(),'safe','image','c5',10,'ok','','image/png','\\x00'),
                (6,1,now(),'safe','image',%s,10,'corrupt','','image/png',NULL),
                (7,1,now(),'safe','document',%s,10,'ok','','application/pdf',NULL),
                (8,1,now(),'safe','document',%s,10,'ok','','application/octet-stream',NULL)""",
                      (sha1(own), sha1(own), sha1(junk), sha1(own), sha1(pdf), sha1(junk)))

        dry = {r["post_id"]: r for r in svb.run(conn)}
        assert set(dry) == {1, 2, 3, 4, 7}               # 5 has its copy, 6 is not shown, 8 is not a PDF
        assert dry[1]["action"] == "would_attach"
        with conn.cursor() as c:
            c.execute("SELECT count(*) FROM post_rendition")
            assert c.fetchone()[0] == 0                   # a dry run writes nothing
        conn.rollback()

        got = {r["post_id"]: r for r in svb.run(conn, apply=True)}
        assert got[1]["action"] == "attached" and got[1]["width"] == 40
        assert got[2] == {"post_id": 2, "action": "skipped", "reason": "original_checksum_mismatch"}
        assert got[3]["reason"].startswith("not_decodable")
        assert got[4]["reason"].startswith("original_unreadable")
        assert got[7]["action"] == "attached" and got[7]["height"] > got[7]["width"]   # the first page, upright
        with conn.cursor() as c:
            c.execute("SELECT r.post_id, r.recipe, o.mime, p.version FROM post_rendition r "
                      "JOIN rendition_object o USING (sha256) JOIN post p ON p.id = r.post_id")
            assert sorted(c.fetchall()) == [(1, "webp-cap1600-q82", "image/webp", 2), (7, "webp-cap1600-q82", "image/webp", 2)]
        conn.rollback()
        assert renditions.path_for(bytes.fromhex(got[1]["view_sha256"]), "image/webp").exists()

        again = {r["post_id"]: r["action"] for r in svb.run(conn, apply=True)}
        assert 1 not in again                             # converges: a post with its view is not selected again

        # a restored original (its file held other bytes until it was put back): --ids --replace remakes view and thumb
        fixed = _png("green")
        (tmp_path / "2.orig").write_bytes(fixed)
        with conn, conn.cursor() as c:
            c.execute("UPDATE post SET checksum = %s WHERE id = 2", (sha1(fixed),))
            c.execute("UPDATE post SET status = 'exact_dup' WHERE id = 2")    # named ids: a duplicate's pictures too
            c.execute("SELECT sha256 FROM post_rendition WHERE post_id = 1 AND kind = 'view'")
            old_view_1 = bytes(c.fetchone()[0])
        out = {r["post_id"]: r for r in svb.run(conn, apply=True, ids=[1, 2], replace=True)}
        assert out[2]["action"] == "replaced" and out[2]["thumb"] is True
        assert out[1]["action"] == "replaced"
        with conn.cursor() as c:
            c.execute("SELECT post_id, kind FROM post_rendition WHERE post_id IN (1, 2) ORDER BY 1, 2")
            assert c.fetchall() == [(1, "thumb"), (1, "view"), (2, "thumb"), (2, "view")]
            c.execute("SELECT sha256 FROM post_rendition WHERE post_id = 1 AND kind = 'view'")
            assert bytes(c.fetchone()[0]) == old_view_1   # the same original makes the same view
        conn.rollback()
        (tmp_path / "2.orig").write_bytes(other)          # a file that does not match is never used to replace
        assert {r["post_id"]: r.get("reason") for r in svb.run(conn, apply=True, ids=[2], replace=True)} == {
            2: "original_checksum_mismatch"}
    finally:
        conn.close()
