#!/usr/bin/env python3
"""Refresh the dashboard's report statistics (dashboard_stat, incident #153). Run by kura-dashboard-stats.timer."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main():
    from sqlalchemy import text
    from api.db.session import async_session
    from api.services.dashboard_stats import refresh
    async with async_session() as db:
        # every statistic is one short transaction (dashboard_stats.refresh); none may sit long enough in front of a
        # migration's ALTER for the writers queued behind it to fail (#239: a 30 s read, then 15 tagging 500s).
        # The slowest healthy one is character coverage, ~3 s.
        await db.execute(text("SET statement_timeout = '10s'"))
        await db.execute(text("SET lock_timeout = '2s'"))
        print(json.dumps(await refresh(db)))
    await write_dashboard_status()


STATUS_DEADLINE_S = 3.0


async def read_owners() -> dict:
    """{prefix: owner_lane} from kura_signal_owner; {} before 0244 or when it cannot be read (rows go without a lane)."""
    from sqlalchemy import text
    from api.db.session import async_session
    try:
        async with async_session() as db:
            if not (await db.execute(text("SELECT to_regclass('public.kura_signal_owner') IS NOT NULL"))).scalar_one():
                return {}
            return {p: lane for p, lane in await db.execute(text("SELECT prefix, owner_lane FROM kura_signal_owner"))}
    except Exception:  # noqa: BLE001 - the status still goes out, without owners
        return {}


async def write_dashboard_status(path: Path | None = None) -> None:
    """The dashboards' alarms as kura-status/1 for Review (#94 step 4), on the same 2-minute cadence. Its failure is
    reported and does not undo the statistics. Each row's owner_lane comes from kura_signal_owner (0244)."""
    import os
    import socket
    from datetime import datetime
    from api.routers.dashboards_index import compute_cards, status_doc
    owners = await read_owners()
    state_dir = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    path = path or state_dir / "kura" / "status" / "kura-dashboards.json"
    from api.db.session import async_session
    from api.routers.dashboards_index import CARDS_KEY
    from api.services.dashboard_stats import store
    try:
        # a fresh process opens its connections inside the first summaries: 150 ms (the index's deadline, for a page)
        # marked areas unreadable that answer in 20-30 ms once warm (1.506.0, 23:3x) — a false warn for Review
        cards = await compute_cards(deadline=STATUS_DEADLINE_S)
        doc = status_doc(cards, host=socket.gethostname(),
                         at=datetime.now().astimezone().isoformat(timespec="seconds"),
                         owners=owners)
    except Exception as exc:  # noqa: BLE001 - the statistics are already stored; say why the status was not written
        print(json.dumps({"kura_status": f"not written: {type(exc).__name__}"}))
        return
    try:    # the index reads these (GET /api/dashboards/summary): an open screen no longer computes them
        async with async_session() as db:
            await store(db, CARDS_KEY, cards)
    except Exception as exc:  # noqa: BLE001 - the screen falls back to computing; the status file still goes out
        print(json.dumps({"dashboard_cards": f"not stored: {type(exc).__name__}"}))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, path)
    print(json.dumps({"kura_status": doc["state"], "rows": len(doc["rows"])}))


if __name__ == "__main__":
    asyncio.run(main())
