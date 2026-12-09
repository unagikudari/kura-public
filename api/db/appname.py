"""Who holds a DB connection, in pg_stat_activity — without importing the API's engine (kura #437)."""
from __future__ import annotations


def application_name() -> str:
    """The lead, 2026-12-04: 15 of 17 connections had no name, so a slow statement could not be told apart as the API's
    or a timer's; 12-06 (#437): 80 places in product code connected without one. KURA_DB_APP names it; otherwise
    kura-api under uvicorn; otherwise the unit's PGAPPNAME (every Python unit sets it to its own name, which libpq uses
    for psycopg2 too); otherwise the script."""
    import os
    import sys
    from pathlib import Path
    name = os.environ.get("KURA_DB_APP")
    if not name:
        argv = " ".join(sys.argv[:3])
        if "uvicorn" in argv or "uvicorn" in sys.modules:
            name = "kura-api"
        else:
            name = os.environ.get("PGAPPNAME") or ("kura:" + (Path(sys.argv[0]).stem if sys.argv and sys.argv[0]
                                                              else "python"))
    return name[:63]


def server_settings() -> dict[str, str]:
    """For asyncpg.connect(server_settings=...) and create_async_engine(connect_args={"server_settings": ...}):
    asyncpg does not read PGAPPNAME."""
    return {"application_name": application_name()}
