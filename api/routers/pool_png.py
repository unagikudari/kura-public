"""A pool's images as PNGs in one zip (owner 2026-12-05 via kuralead: 『pool からまとめて PNG でダウンロードしたい』).

    GET /api/pools/{pool_id_or_name}/png.zip

The zip is streamed: the post list (ids, types, mime) is read first, then each post is read, converted and written
as its own entry before the next one is touched, so a large pool never sits in memory (one image at a time) and the
response starts as soon as the list is read. Entries are stored, not deflated (PNG is already compressed); zip64 so a
pool past 4 GiB still opens.

What goes in, in pool order, each name prefixed with its place (0001_…):

  <n>_<post_id>.png            from the original — the original's own bytes when it is a PNG, else converted.
  <n>_<post_id>.from-webp.png  the original is not here (moved to the external disk, or the archive did not answer):
                               converted from the viewing WebP (cap 1600 / q82). Named apart because a conversion of
                               the viewing copy is not the original (owner 2026-10-19: 変換した画像を元バイトと同一と
                               扱わない).
  skipped.txt                  last: every post left out and why (video, animation, flash, document, unreadable).

Visibility and sign-in are the pool page's: a hidden pool is 404, and the request comes through the same signed-in
proxy as GET /api/pools/{id}.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import time
import urllib.parse
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.session import async_session, get_db
from api.services import hashing, originals

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["pools"])

SKIP_TYPES = {"video": "動画", "animation": "アニメーション", "flash": "flash", "document": "文書"}
# Downloads converting at once in this worker; another one waits its turn rather than doubling the CPU.
_SLOTS = asyncio.Semaphore(2)
CHUNK = 1 << 20


def _data_dir() -> Path:
    from api.config import DATA_DIR
    return Path(DATA_DIR)


# The extensions an original is stored under (api/routers/posts.py MIME_EXT, and jpeg for older uploads).
ORIGINAL_EXTS = ("png", "jpg", "jpeg", "webp", "gif", "bmp", "avif")


def _original_location(post_id: int) -> originals.Location | None:
    """The original under DATA_DIR/posts (the current salt, then a migration's other one). Found by name, not by
    post."mime-type" — a materialized post says image/webp while its original keeps its own extension — and by
    trying the few possible names, never by listing the directory (two million entries: seconds per post).

    A symlink whose target is reachable here (the external disk is attached) is read through; one that is not
    falls to the archive reader when this node has one (originals.classify), else to the viewing copy."""
    posts = _data_dir() / "posts"
    for h in (hashing.get_security_hash(post_id), hashing.get_secondary_hash(post_id), hashing.get_legacy_hash(post_id)):
        if not h:
            continue
        for ext in ORIGINAL_EXTS:
            path = posts / f"{post_id}_{h}.{ext}"
            if not os.path.lexists(path):
                continue
            loc = originals.classify(path)
            if loc is not None:
                return loc
            if path.is_file():                      # a symlink classify does not name, with a reachable target
                return originals.Location("local", path)
    return None


PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _to_png(raw: bytes) -> bytes:
    from api.services.image_formats import open_image
    with open_image(io.BytesIO(raw)) as im:
        if getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) > 1:
            raise _Animated()
        if im.mode in ("CMYK", "YCbCr", "LAB", "HSV"):
            im = im.convert("RGB")
        elif im.mode not in ("1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"):
            im = im.convert("RGBA")
        out = io.BytesIO()
        im.save(out, "PNG", compress_level=1)   # 3x faster than 6 for ~18% more bytes (primary, 12-05)
        return out.getvalue()


class _Animated(Exception):
    pass


def _png_from_original(row: dict) -> tuple[bytes, bool] | None:
    """(png, True) from the original, or None when the original is not readable here."""
    loc = _original_location(row["id"])
    if loc is None:
        return None
    ident = originals.identity_from_row(row["sha256"], row["checksum_md5"], row["checksum"], row["file_size"])
    try:
        raw = originals.original_bytes(loc, ident)
    except (originals.OriginalUnavailable, OSError):
        return None
    if raw[:8] == PNG_MAGIC:
        from api.services.image_formats import open_image
        with open_image(io.BytesIO(raw)) as im:          # an APNG is an animation, not a picture
            if getattr(im, "n_frames", 1) > 1:
                raise _Animated()
        return raw, True
    return _to_png(raw), True


def _read_rendition(row: dict) -> bytes | None:
    from api.services import renditions
    try:
        return renditions.path_for(bytes(row["view_sha"]), row["view_mime"]).read_bytes()
    except (OSError, KeyError):
        return None


async def _view_bytes(row: dict) -> bytes | None:
    """The viewing copy: the rendition store's file (docs/notes/rendition-store-ideal.md), else the legacy column."""
    if row.get("view_sha") is not None:
        data = await asyncio.to_thread(_read_rendition, row)
        if data:
            return data
    if row.get("has_data"):
        async with async_session() as s:
            data = await s.scalar(text("SELECT data FROM post WHERE id = :i"), {"i": row["id"]})
        return bytes(data) if data else None
    return None


class _ZipSink(io.RawIOBase):
    """An unseekable sink zipfile writes into; the generator drains it between entries."""

    def __init__(self):
        self.buf = bytearray()

    def writable(self):
        return True

    def write(self, b):
        self.buf += b
        return len(b)

    def drain(self) -> bytes:
        out = bytes(self.buf)
        self.buf.clear()
        return out


async def _posts(db: AsyncSession, pool_id_or_name: str) -> tuple[int, list[dict]]:
    try:
        pid = int(pool_id_or_name)
        pool = (await db.execute(text("SELECT id, hidden FROM pool WHERE id = :p"), {"p": pid})).mappings().first()
    except ValueError:
        pool = (await db.execute(text(
            "SELECT p.id, p.hidden FROM pool p JOIN pool_name n ON n.pool_id = p.id WHERE n.name = :n LIMIT 1"),
            {"n": pool_id_or_name})).mappings().first()
    if pool is None or pool["hidden"]:
        raise HTTPException(status_code=404, detail="Pool not found")
    rows = (await db.execute(text(
        'SELECT p.id, p.type, p."mime-type" AS mime, p.sha256, p.checksum_md5, p.checksum, p.file_size, '
        "p.data IS NOT NULL AS has_data, o.sha256 AS view_sha, o.mime AS view_mime "
        "FROM pool_post pp JOIN post p ON p.id = pp.post_id "
        "LEFT JOIN post_rendition r ON r.post_id = p.id AND r.kind = 'view' "
        "LEFT JOIN rendition_object o ON o.sha256 = r.sha256 "
        "WHERE pp.pool_id = :p ORDER BY pp.ord, pp.post_id"),
        {"p": pool["id"]})).mappings().all()
    return pool["id"], [dict(r) for r in rows]


@router.get("/pools/{pool_id_or_name}/png.zip")
async def pool_png_zip(pool_id_or_name: str, db: AsyncSession = Depends(get_db)) -> StreamingResponse:
    pool_id, rows = await _posts(db, pool_id_or_name)
    width = max(4, len(str(len(rows))))

    async def body():
        sink = _ZipSink()
        skipped: list[str] = []
        made = {"original": 0, "webp": 0}
        started = time.monotonic()
        async with _SLOTS:
            zf = zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True)
            for n, row in enumerate(rows, 1):
                why = SKIP_TYPES.get(row["type"])
                png, from_original = None, False
                if why is None:
                    try:
                        got = await asyncio.to_thread(_png_from_original, row)
                        if got is None:
                            view = await _view_bytes(row)
                            if view:
                                got = (await asyncio.to_thread(_to_png, view), False)
                        if got is None:
                            why = "原本も閲覧用 WebP もここで読めない"
                        else:
                            png, from_original = got
                    except _Animated:
                        why = "アニメーション"
                    except Exception as exc:  # noqa: BLE001 - one bad image does not end the download
                        log.warning("pool %s post %s: %s", pool_id, row["id"], exc)
                        why = f"変換できない ({type(exc).__name__})"
                if why is not None:
                    skipped.append(f"{n:0{width}d}\t{row['id']}\t{row['mime']}\t{why}")
                    continue
                name = f"{n:0{width}d}_{row['id']}{'' if from_original else '.from-webp'}.png"
                made["original" if from_original else "webp"] += 1
                info = zipfile.ZipInfo(name, date_time=time.localtime()[:6])
                info.compress_type = zipfile.ZIP_STORED
                with zf.open(info, "w", force_zip64=True) as entry:
                    for i in range(0, len(png), CHUNK):
                        entry.write(png[i:i + CHUNK])
                        if len(sink.buf) >= CHUNK:
                            yield sink.drain()
                del png
                if sink.buf:
                    yield sink.drain()
            lines = ["順番\tpost_id\tmime\t理由", *skipped] if skipped else ["(なし)"]
            zf.writestr("skipped.txt", "\n".join(lines) + "\n")
            zf.close()
            yield sink.drain()
        log.info("pool %s png.zip: %d from originals, %d from webp, %d skipped, %.1fs",
                 pool_id, made["original"], made["webp"], len(skipped), time.monotonic() - started)

    filename = f"pool-{pool_id}-png.zip"
    return StreamingResponse(body(), media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename=\"{filename}\"; filename*=UTF-8''{urllib.parse.quote(filename)}",
        "Cache-Control": "no-store",
    })
