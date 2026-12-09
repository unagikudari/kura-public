"""Refresh the queue's derived priority from the declarations (0234, #191). Run by kura-tagger-gt-sync.service.

tagging_priority is the source of truth; post_tagging_work.priority is derived and only
tagger_governed_refresh_tagging_priority writes it. This entry point just calls it and prints how many rows changed."""
from __future__ import annotations

import asyncio
import sys


async def refresh() -> int:
    from sqlalchemy import text
    from api.db.session import async_session
    async with async_session() as db:
        n = (await db.execute(text("SELECT tagger_governed_refresh_tagging_priority()"))).scalar()
        await db.commit()
    return int(n or 0)


def main() -> int:
    n = asyncio.run(refresh())
    print(f"[tagging_priority] refreshed: {n} rows changed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
