#!/usr/bin/env python3
"""Agent credentials for Kura: one dedicated user per seat, one expiring token.

    python3 scripts/agent_token.py issue  --user nodeb-muse --purpose kura-api --create-user --output ~/nodeb-muse.env
    python3 scripts/agent_token.py rotate --user nodeb-muse --purpose kura-api --output ~/nodeb-muse.env.new
    python3 scripts/agent_token.py revoke --user nodeb-muse --purpose kura-api
    python3 scripts/agent_token.py list   --user nodeb-muse

The token of a seat is a user_token row of that seat's own (non-administrator)
user, noted ``agent <seat> (<issuer> <date>) <purpose>`` — the note class is
what api/access.py confines to the purpose's mutation allowlist. The value is
written only to the --output file (exclusive new 0600, fsynced before any SQL,
never to stdout, argv or logs); receipts carry the note, expiry and row id,
never the token. Expiry is mandatory: --days must be >= 1 (default 90).
Revocation disables the row; rotation disables the old rows of the same
purpose and issues a new one in one transaction. A failure after SQL started
keeps the staged file — the commit may have landed and the file is then the
only copy of the token (same discipline as tagger_worker_setup.py).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api.db.appname import server_settings  # noqa: E402
from ops.install.node_files import node_file  # noqa: E402
from scripts.human_login_source import environment  # noqa: E402

_PURPOSE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def build_note(user: str, issuer: str, purpose: str, today: str) -> str:
    return f"agent {user} ({issuer} {today}) {purpose}"[:128]


def stage(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        d = os.open(path.resolve().parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(d)
        finally:
            os.close(d)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def arguments():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--environment", type=Path, default=node_file("api/env"))
    sub = p.add_subparsers(dest="operation", required=True)
    for op in ("issue", "rotate"):
        q = sub.add_parser(op)
        q.add_argument("--user", required=True)
        q.add_argument("--purpose", default="kura-api")
        q.add_argument("--days", type=int, default=90)
        q.add_argument("--issuer", default=os.environ.get("KURA_OPERATOR") or "operator")
        q.add_argument("--url", default=os.environ.get("KURA_URL") or "http://127.0.0.1:8001")
        q.add_argument("--output", type=Path, required=True, help="Exclusive new owned 0600 file; never stdout")
        if op == "issue":
            q.add_argument("--create-user", action="store_true",
                           help="create the seat's regular-rank user when absent")
    q = sub.add_parser("revoke")
    q.add_argument("--user", required=True)
    q.add_argument("--purpose", default=None, help="omit to revoke every agent token of the user")
    q = sub.add_parser("list")
    q.add_argument("--user", required=True)
    return p.parse_args()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


async def _user_id(c, name: str) -> int | None:
    from sqlalchemy import text
    row = (await c.execute(text(
        'SELECT id, rank FROM "user" WHERE name = :n'), {"n": name})).mappings().first()
    return row


async def _ensure_user(c, args, now) -> int:
    from sqlalchemy import text
    row = await _user_id(c, args.user)
    if row is not None:
        if row["rank"] == "administrator":
            raise LookupError("refusing_an_administrator_user")
        return int(row["id"])
    if not getattr(args, "create_user", False):
        raise LookupError("no_such_user")
    uid = (await c.execute(text(
        'INSERT INTO "user" (name, rank, creation_time, avatar_style, version, password_revision) '
        "VALUES (:n, 'regular', :now, 'gravatar', 1, 0) RETURNING id"),
        {"n": args.user, "now": now})).scalar_one()
    return int(uid)


def _purpose_of(note: str | None) -> str | None:
    if not note or not note.startswith("agent "):
        return None
    if re.match(r"^agent \S+ \([^)]*\)$", note):
        return "legacy"  # pre-purpose token, issued before the scoped gate
    tail = note.rsplit(") ", 1)[-1].strip()
    return tail if _PURPOSE.match(tail) else None


async def _issue(args, rotate: bool) -> dict:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    if not _PURPOSE.match(args.purpose or ""):
        raise ValueError("invalid_purpose")
    if args.days < 1:
        raise ValueError("expiry_required_days_must_be_positive")
    config = environment(args.environment)
    if not config.get("DATABASE_URL"):
        raise RuntimeError("database_not_configured")
    url = config["DATABASE_URL"].replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(url, hide_parameters=True, connect_args={"server_settings": server_settings()})
    now = _now()
    expires = now + timedelta(days=args.days)
    note = build_note(args.user, args.issuer, args.purpose, now.date().isoformat())
    token = str(uuid.uuid4())
    try:
        async with engine.connect() as c:  # refuse before the file exists
            row = await _user_id(c, args.user)
            if row is not None and row["rank"] == "administrator":
                raise LookupError("refusing_an_administrator_user")
            if row is None and not getattr(args, "create_user", False) and not rotate:
                raise LookupError("no_such_user")
        stage(args.output,
              f"KURA_URL={args.url}\nKURA_USER={args.user}\nKURA_TOKEN={token}\n"
              f"KURA_AGENT_PURPOSE={args.purpose}\nKURA_AGENT_NOTE={note}\n"
              f"KURA_AGENT_EXPIRES={expires.isoformat()}\n")
        try:
            async with engine.begin() as c:
                uid = await _ensure_user(c, args, now)
                if rotate:
                    rows = (await c.execute(text(
                        "SELECT id, note FROM user_token WHERE user_id = :u AND enabled ORDER BY id FOR UPDATE"),
                        {"u": uid})).mappings().all()
                    for r in rows:
                        if _purpose_of(r["note"]) == args.purpose:
                            await c.execute(text(
                                "UPDATE user_token SET enabled = false, last_edit_time = :now WHERE id = :id"),
                                {"now": now, "id": r["id"]})
                tid = (await c.execute(text(
                    "INSERT INTO user_token (user_id, token, note, enabled, expiration_time, creation_time, version) "
                    "VALUES (:u, :t, :note, true, :exp, :now, 1) RETURNING id"),
                    {"u": uid, "t": token, "note": note, "exp": expires, "now": now})).scalar_one()
        except LookupError:  # refused inside the transaction: rolled back
            args.output.unlink(missing_ok=True)
            raise
        except BaseException:
            print("Operation not confirmed; private output retained for reconciliation", file=sys.stderr)
            raise
        return {"state": "committed", "operation": "rotate" if rotate else "issue",
                "user": args.user, "note": note, "expires_at": expires.isoformat(),
                "token_id": int(tid), "env_file": str(args.output)}
    finally:
        await engine.dispose()


async def _revoke_or_list(args, revoke: bool) -> dict:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    config = environment(args.environment)
    if not config.get("DATABASE_URL"):
        raise RuntimeError("database_not_configured")
    url = config["DATABASE_URL"].replace("postgresql://", "postgresql+asyncpg://", 1)
    engine = create_async_engine(url, hide_parameters=True, connect_args={"server_settings": server_settings()})
    try:
        async with engine.begin() as c:
            row = await _user_id(c, args.user)
            if row is None:
                raise LookupError("no_such_user")
            uid = int(row["id"])
            rows = (await c.execute(text(
                "SELECT id, note, enabled, expiration_time, creation_time FROM user_token "
                "WHERE user_id = :u ORDER BY id"), {"u": uid})).mappings().all()
            mine = [r for r in rows if _purpose_of(r["note"]) is not None
                    and (not revoke or args.purpose is None or _purpose_of(r["note"]) == args.purpose)]
            if not revoke:
                return {"user": args.user, "tokens": [
                    {"token_id": int(r["id"]), "note": r["note"], "enabled": bool(r["enabled"]),
                     "expires_at": r["expiration_time"].isoformat() if r["expiration_time"] else None,
                     "created_at": r["creation_time"].isoformat() if r["creation_time"] else None}
                    for r in mine]}
            now = _now()
            n = 0
            for r in mine:
                if r["enabled"]:
                    await c.execute(text(
                        "UPDATE user_token SET enabled = false, last_edit_time = :now WHERE id = :id"),
                        {"now": now, "id": r["id"]})
                    n += 1
            return {"state": "committed", "operation": "revoke", "user": args.user,
                    "purpose": args.purpose, "revoked": n}
    finally:
        await engine.dispose()


async def run(args) -> dict:
    if args.operation == "issue":
        return await _issue(args, rotate=False)
    if args.operation == "rotate":
        return await _issue(args, rotate=True)
    return await _revoke_or_list(args, revoke=args.operation == "revoke")


def main() -> int:
    args = arguments()
    try:
        result = asyncio.run(run(args))
    except LookupError as e:
        print(json.dumps({"state": "refused", "error": str(e)}))
        return 2
    except ValueError as e:
        print(json.dumps({"state": "refused", "error": str(e)}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
