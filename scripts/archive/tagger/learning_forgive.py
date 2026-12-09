#!/usr/bin/env python3
# Description: take back failures Kura itself caused on a learning event (tagger_learning_step 'forgive', 0222)
# Kind: one-off operator command (primary)
# Effects: one governed step: failure_count lowered by --forgive, backoff lifted, the reason recorded
# Requires: migration 0222 (owner's superuser upgrade)
"""Example (2026-11-29, the stale refusal copy of 1.390.0):
    python3 tagger/learning_forgive.py --tag smegma --event 8926 --forgive 1 \\
        --why "1.390.0 stale received-job-result copy (fixed 1.397.1)"
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def forgive(tag, event, count, why):
    from api.db.session import async_session
    from api.tagger_core.transitions import acquire_lease, release_lease
    from tagger import learning_execution as execution

    async with async_session() as db:
        lease = await acquire_lease(db, "lifecycle:" + tag, lease_seconds=60)
        try:
            current = await execution.read(db, event)
            row = await execution.step(db, tag=tag, event_id=event, lease=lease, previous=current,
                                       action="forgive", payload={"forgive": count, "why": why})
        finally:
            await release_lease(db, lease)
    return row


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tag", required=True); ap.add_argument("--event", type=int, required=True)
    ap.add_argument("--forgive", type=int, required=True); ap.add_argument("--why", required=True)
    a = ap.parse_args()
    row = asyncio.run(forgive(a.tag, a.event, a.forgive, a.why))
    print(json.dumps({k: (str(v) if v is not None else None) for k, v in dict(row).items()
                      if k in ("event_id", "state", "failure_count", "retry_after", "reason")}))


if __name__ == "__main__":
    main()
