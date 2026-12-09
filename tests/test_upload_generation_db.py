"""#298: the upload route takes a generation record (docs/notes/upload-generation.md) — on the real schema: written in
the post's transaction as read_from 'writer'; a maker's record is never overwritten (a duplicate upload keeps it, the PUT
refuses with 409); a row the backfill read from post.source is replaced; a record naming a post that does not exist
leaves no post behind; keys and values are checked before the file is read."""
from __future__ import annotations

import asyncio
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


def png(seed: int) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (seed % 256, (seed * 7) % 256, (seed * 13) % 256)).save(buf, "PNG")
    return buf.getvalue()


def test_parse_takes_only_the_records_keys_and_values():
    from api.errors import KuraError
    from api.services import post_generation as G
    assert G.parse("") is None and G.parse(None) is None
    ok = G.parse('{"model": "m", "seed": 7, "loras": ["a.safetensors:0.8"], "derived_from": 3, "note": null}')
    assert ok == {"model": "m", "seed": 7, "loras": ["a.safetensors:0.8"], "derived_from": 3}
    for bad, error in (('{"sampler": "x"}', "generation_unknown_keys"), ('{"seed": -1}', "generation_bad_value"),
                       ('{"seed": true}', "generation_bad_value"), ('{"loras": "a"}', "generation_bad_value"),
                       ('{"model": " "}', "generation_bad_value"), ("{}", "generation_empty"),
                       ("[1]", "generation_not_object"), ("{", "generation_not_json")):
        with pytest.raises(KuraError) as e:
            G.parse(bad)
        assert e.value.status == 422 and e.value.error == error, bad


def test_the_record_is_written_with_the_post_and_never_overwritten(db_url, monkeypatch, tmp_path):
    import sqlalchemy as sa
    from fastapi import UploadFile
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from api.errors import KuraError
    from api.routers import posts as P, upload as U
    from api.services import post_generation as G

    monkeypatch.setattr(U.files, "names", lambda kind, pid, mime=None: [tmp_path / f"{kind}-{pid}"])
    monkeypatch.setattr(U.renditions, "ROOT", tmp_path / "renditions")

    async def scenario():
        engine = create_async_engine(db_url)
        async with engine.begin() as db:   # the archive's owner, whom uploads are filed under
            await db.execute(sa.text('INSERT INTO "user"(id,creation_time,version,name,password_revision,rank,avatar_style) '
                                     "VALUES (1, now(), 1, 'owner', 0, 'administrator', 'gravatar') ON CONFLICT DO NOTHING"))

        async def upload(seed, generation):
            async with AsyncSession(engine, expire_on_commit=False) as db:
                body = await U._upload_post(file=UploadFile(io.BytesIO(b""), filename=f"g{seed}.png"), data=png(seed),
                                            generation=G.parse(generation), db=db)
            return body if isinstance(body, dict) else __import__("json").loads(body.body)

        async def row(pid):
            async with AsyncSession(engine, expire_on_commit=False) as db:
                return (await db.execute(sa.text("SELECT * FROM post_generation WHERE post_id = :p"),
                                         {"p": pid})).mappings().first()

        async def posts():
            async with AsyncSession(engine, expire_on_commit=False) as db:
                return (await db.execute(sa.text("SELECT count(*) FROM post"))).scalar()

        first = await upload(1, '{"model": "base-a", "seed": 11, "loras": ["x:0.6"], "batch": "b1", "note": "n"}')
        assert first["generation"] == "written" and not first["duplicate"]
        r = await row(first["id"])
        assert (r["read_from"], r["model"], r["seed"], list(r["loras"]), r["batch"]) == ("writer", "base-a", 11, ["x:0.6"], "b1")

        # the same bytes again with another record: the post is the same, the maker's record stays
        again = await upload(1, '{"model": "base-b"}')
        assert again["duplicate"] and again["id"] == first["id"] and again["generation"] == "kept"
        assert (await row(first["id"]))["model"] == "base-a"
        assert (await upload(1, '{"model": "base-a", "seed": 11, "loras": ["x:0.6"], "batch": "b1", "note": "n"}'))["generation"] == "same"

        # a record naming a post that does not exist: refused, and the new post is not left behind
        before = await posts()
        with pytest.raises(KuraError) as e:
            await upload(2, '{"derived_from": 99999999}')
        assert e.value.error == "generation_unknown_post" and await posts() == before

        # the later route: a backfill row (read from post.source) is replaced; a maker's row is refused with 409
        second = await upload(3, None)
        assert "generation" not in second
        async with engine.begin() as db:
            await db.execute(sa.text("INSERT INTO post_generation (post_id, read_from, note) VALUES (:p, 'unreadable', NULL)"),
                             {"p": second["id"]})
        async with AsyncSession(engine, expire_on_commit=False) as db:
            out = await P.put_generation(second["id"], {"derived_from": first["id"], "note": "upscale"}, db=db, auth_user=None)
        assert out == {"post_id": second["id"], "generation": "written"}
        r = await row(second["id"])
        assert (r["read_from"], r["derived_from"], r["note"]) == ("writer", first["id"], "upscale")
        async with AsyncSession(engine, expire_on_commit=False) as db:
            with pytest.raises(KuraError) as e:
                await P.put_generation(second["id"], {"note": "other"}, db=db, auth_user=None)
        assert e.value.status == 409 and (await row(second["id"]))["note"] == "upscale"
        async with AsyncSession(engine, expire_on_commit=False) as db:
            with pytest.raises(KuraError) as e:
                await P.put_generation(second["id"], {"derived_from": second["id"]}, db=db, auth_user=None)
        assert e.value.error == "generation_bad_value"
        await engine.dispose()

    asyncio.run(scenario())
