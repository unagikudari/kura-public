"""Async SQLAlchemy engine and session factory."""

import os

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from api.config import DATABASE_URL

# pool_pre_ping: a pooled connection that PostgreSQL closed (a restart, an idle timeout) is
# replaced before use instead of surfacing as the first request's 503 or 500.
# jit off: the API answers interactive requests. PostgreSQL's JIT compiles a plan whose cost estimate is high and
# spent ~800 ms compiling a 110 ms review-catalog read (2026-11-29, owner's budget: 40 ms, over 200 ms an incident).
from api.db.appname import application_name  # noqa: E402  (kura #437: shared with the scripts)


_SERVER_SETTINGS = {"jit": "off", "application_name": application_name()}
if os.environ.get("KURA_DB_READ_ONLY") == "1":   # a branch smoke against production data: the database refuses every write
    _SERVER_SETTINGS["default_transaction_read_only"] = "on"
# A worker's connections: 5 kept, 10 more at a peak (the API's screen workers). The small worker groups — thumbnails,
# machine writes (docs/notes/machine-workers.md) — set less in their units: every group's ceiling counts against the
# server's max_connections (100, 97 usable, 12-07), and a rolling reload holds the old workers' for a while too.
POOL_SIZE = int(os.environ.get("KURA_DB_POOL_SIZE") or 5)
MAX_OVERFLOW = int(os.environ.get("KURA_DB_MAX_OVERFLOW") or 10)
engine = create_async_engine(DATABASE_URL, echo=False, pool_size=POOL_SIZE, max_overflow=MAX_OVERFLOW, pool_pre_ping=True,
                             connect_args={"server_settings": _SERVER_SETTINGS})
async_session = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncSession:
    async with async_session() as session:
        yield session
