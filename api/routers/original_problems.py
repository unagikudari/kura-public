"""Resolve a post's original problem once the original is back (post_original_problem, 0274; the original-storage side
owns it and does not write the database).

POST /api/original-problems/{post_id}/resolve {"by": "<who restored it>"}
  Only for bytes_mismatch and file_missing: the server hashes every name of the post's original and resolves the row
  only when each sha1 equals post.checksum — a resolution is a proof, not a claim. corrupt and encrypted cannot be proved
  this way (a corrupt post's checksum came from the broken bytes; an encrypted original already matches) and are
  refused here.
"""
from __future__ import annotations

import hashlib
import os

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import get_current_user, require_api_key
from api.db.models import User
from api.db.session import get_db
from api.errors import KuraError
from api.services import files

PROVABLE = ("bytes_mismatch", "file_missing")


def canonical():
    if os.environ.get("KURA_DB_ROLE", "canonical").lower() != "canonical":
        raise KuraError(503, "original_problem_canonical_required", fix="Use the canonical Kura API.")


router = APIRouter(prefix="/api/original-problems", dependencies=[Depends(canonical), Depends(require_api_key)])


class Resolve(BaseModel):
    by: str = Field(min_length=1, max_length=100, description="who restored the original (a lane or a person)")


def _sha1(path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


@router.post("/{post_id}/resolve")
async def resolve(post_id: int, body: Resolve, db: AsyncSession = Depends(get_db),
                  user: User = Depends(get_current_user)) -> dict:
    row = (await db.execute(text(
        "SELECT o.kind, o.resolved_at, p.checksum, p.\"mime-type\" FROM post_original_problem o "
        "JOIN post p ON p.id = o.post_id WHERE o.post_id = :p FOR UPDATE OF o"), {"p": post_id})).first()
    if row is None:
        raise KuraError(404, "original_problem_not_found", context={"post_id": post_id},
                        fix="Only a post with a recorded original problem can be resolved.")
    kind, resolved_at, checksum, mime = row
    if resolved_at is not None:
        return {"post_id": post_id, "resolved": True, "already": True}
    if kind not in PROVABLE:
        raise KuraError(409, "original_problem_not_provable", context={"post_id": post_id, "kind": kind},
                        fix=f"Only {', '.join(PROVABLE)} can be resolved by a checksum match; ask the tagger lane.")
    found = []
    for path in files.names("content", post_id, mime):
        if os.path.exists(path):
            found.append((str(path), _sha1(path)))
    bad = [p for p, h in found if h != checksum]
    if not found or bad:
        raise KuraError(409, "original_problem_still_broken",
                        context={"post_id": post_id, "names": len(found), "mismatched": bad},
                        fix="Every name of the original must exist and its sha1 must equal post.checksum.")
    await db.execute(text(
        "UPDATE post_original_problem SET resolved_at = now(), resolved_by = :by WHERE post_id = :p"),
        {"p": post_id, "by": f"{body.by} (user {user.name})"})
    await db.commit()
    return {"post_id": post_id, "resolved": True, "names_checked": len(found)}
