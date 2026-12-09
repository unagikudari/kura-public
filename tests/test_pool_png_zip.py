"""GET /api/pools/{id}/png.zip (owner 2026-12-05): a streamed zip, pool order, the original's PNG as is, other
originals converted, the viewing WebP only when the original is not here (and named .from-webp.png), videos and
animations in skipped.txt, a hidden pool 404."""
import asyncio
import io
import zipfile

import pytest
from PIL import Image


def _img(fmt, size=(8, 6), color=(200, 10, 10), **kw):
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, fmt, **kw); return b.getvalue()


def _anim_gif():
    b = io.BytesIO()
    frames = [Image.new("RGB", (4, 4), c) for c in ((255, 0, 0), (0, 255, 0))]
    frames[0].save(b, "GIF", save_all=True, append_images=frames[1:]); return b.getvalue()


@pytest.fixture()
def call(monkeypatch):
    from fastapi import FastAPI, HTTPException
    from httpx import ASGITransport, AsyncClient
    from api.db.session import get_db
    from api.routers import pool_png

    png_original = _img("PNG")
    store = {  # post_id -> (type, mime, original bytes or None, webp bytes or None)
        11: ("image", "image/png", png_original, _img("WEBP")),
        12: ("image", "image/jpeg", _img("JPEG"), _img("WEBP")),
        13: ("image", "image/jpeg", None, _img("WEBP", color=(1, 2, 3))),
        14: ("video", "video/mp4", b"x", None),
        15: ("image", "image/gif", _anim_gif(), None),
        16: ("image", "image/jpeg", None, None),
    }
    order = [12, 11, 14, 13, 15, 16]

    async def posts(db, ident):
        if ident == "hidden":
            raise HTTPException(404, "Pool not found")
        return 7, [{"id": i, "type": store[i][0], "mime": store[i][1], "sha256": None, "checksum_md5": None,
                    "checksum": "", "file_size": None, "has_data": store[i][3] is not None and i != 13,
                    "view_sha": b"\x13" if i == 13 else None, "view_mime": "image/webp"} for i in order]

    def from_original(row):
        raw = store[row["id"]][2]
        if raw is None:
            return None
        return (raw, True) if row["mime"] == "image/png" else (pool_png._to_png(raw), True)

    class Session:
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def scalar(self, stmt, params): return store[params["i"]][3]

    monkeypatch.setattr(pool_png, "_posts", posts)
    monkeypatch.setattr(pool_png, "_png_from_original", from_original)
    monkeypatch.setattr(pool_png, "async_session", Session)
    monkeypatch.setattr(pool_png, "_read_rendition", lambda row: store[row["id"]][3])   # 13: the rendition store
    app = FastAPI(); app.include_router(pool_png.router)

    async def no_db():
        yield None
    app.dependency_overrides[get_db] = no_db

    def run(path):
        async def go():
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
                return await c.get(path)
        return asyncio.run(go())
    return run, png_original


def test_the_zip_has_the_pool_in_order_and_names_conversions_apart(call):
    run, png_original = call
    r = run("/api/pools/7/png.zip")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert "pool-7-png.zip" in r.headers["content-disposition"]
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.testzip() is None
    assert z.namelist() == ["0001_12.png", "0002_11.png", "0004_13.from-webp.png", "skipped.txt"]
    assert z.read("0002_11.png") == png_original                       # a PNG original goes in untouched
    for n in ("0001_12.png", "0004_13.from-webp.png"):
        with Image.open(io.BytesIO(z.read(n))) as im:
            assert im.format == "PNG" and im.size == (8, 6)
    skipped = z.read("skipped.txt").decode()
    assert "0003\t14\tvideo/mp4\t動画" in skipped
    assert "0005\t15\timage/gif\tアニメーション" in skipped
    assert "0006\t16\timage/jpeg\t原本も閲覧用 WebP もここで読めない" in skipped


def test_a_hidden_pool_is_not_found(call):
    run, _ = call
    assert run("/api/pools/hidden/png.zip").status_code == 404


def test_the_original_is_found_under_its_content_name(tmp_path, monkeypatch):
    from api.routers import pool_png
    (tmp_path / "posts").mkdir()
    monkeypatch.setattr(pool_png, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(pool_png.hashing, "get_security_hash", lambda i: "0123456789abcdef")
    monkeypatch.setattr(pool_png.hashing, "get_secondary_hash", lambda i: None)
    monkeypatch.setattr(pool_png.hashing, "get_legacy_hash", lambda i: None)
    (tmp_path / "posts" / "5_0123456789abcdef.jpg").write_bytes(_img("JPEG"))
    (tmp_path / "posts" / "7_0123456789abcdef.png").write_bytes(png := _img("PNG"))
    # a materialized post says image/webp; its original keeps its own name and bytes
    assert pool_png._png_from_original({"id": 7, "mime": "image/webp", "sha256": None, "checksum_md5": None,
                                        "checksum": "", "file_size": None}) == (png, True)
    row = {"id": 5, "mime": "image/webp", "sha256": None, "checksum_md5": None, "checksum": "", "file_size": None}
    png, from_original = pool_png._png_from_original(row)
    assert from_original and png[:8] == b"\x89PNG\r\n\x1a\n"
    assert pool_png._png_from_original({**row, "id": 6}) is None          # not here: the caller falls back to WebP
    # a symlink to the external disk that classify does not name is read through while the disk is attached
    disk = tmp_path / "disk"; disk.mkdir(); (disk / "9_x.png").write_bytes(png)
    (tmp_path / "posts" / "9_0123456789abcdef.png").symlink_to(disk / "9_x.png")
    assert pool_png._png_from_original({**row, "id": 9}) == (png, True)
    (disk / "9_x.png").unlink()                                          # detached: no original here
    assert pool_png._png_from_original({**row, "id": 9}) is None
