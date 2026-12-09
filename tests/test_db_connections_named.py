"""kura #437 (the lead 12-06): every Kura connection names itself in pg_stat_activity. libpq (psycopg2) takes the unit's
PGAPPNAME (tests/test_units_name_db_connections.py); asyncpg does not read it, so an asyncpg connection or an async
engine passes api.db.appname.server_settings(). The list below is what was unnamed on 12-06 — it only shrinks."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CALL = re.compile(r"\b(asyncpg\.connect|asyncpg\.create_pool|create_async_engine)\s*\(")
UNNAMED_12_06 = {
    "scripts/archive/legacy/regen_video_thumbs.py", "scripts/archive/legacy/reorder_pool_by_filename.py",
    "scripts/legacy/backfill_post_tag_locked.py", "scripts/legacy/backfill_tag_categories.py",
    "scripts/legacy/backfill_tags.py", "scripts/legacy/bootstrap_tag_pin_inventory.py",
    "scripts/legacy/derive_copyright_implications.py", "scripts/legacy/localize_tag_names_ja.py",
    "scripts/legacy/sync_artist_links.py",
}


def unnamed() -> set[str]:
    files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    out = set()
    for f in files:
        if f.startswith(("tests/", "api/alembic/")) or "/tests/" in f:
            continue
        s = (ROOT / f).read_text(errors="replace")
        for m in CALL.finditer(s):
            i, depth = m.end(), 1
            while i < len(s) and depth:
                depth += {"(": 1, ")": -1}.get(s[i], 0)
                i += 1
            if "server_settings" not in s[m.end():i] and "application_name" not in s[m.end():i]:
                out.add(f)
    return out


def test_every_async_connection_names_itself():
    new = unnamed() - UNNAMED_12_06
    assert not new, (f"asyncpg connections / async engines without a name: {sorted(new)} — pass "
                     "server_settings=server_settings() (connect_args={'server_settings': ...} for an engine), "
                     "from api.db.appname")


def test_the_list_of_old_unnamed_connections_only_shrinks():
    fixed = UNNAMED_12_06 - unnamed()
    assert not fixed, f"named now — take them off UNNAMED_12_06: {sorted(fixed)}"


def test_the_name_prefers_the_units_pgappname_for_a_script(monkeypatch):
    from api.db import appname
    monkeypatch.delenv("KURA_DB_APP", raising=False)
    monkeypatch.setenv("PGAPPNAME", "kura-age-stock.service")
    monkeypatch.setattr(appname.sys if hasattr(appname, "sys") else __import__("sys"), "argv", ["scripts/x.py"])
    import sys
    if "uvicorn" in sys.modules:
        return
    assert appname.application_name() == "kura-age-stock.service"
    assert appname.server_settings() == {"application_name": "kura-age-stock.service"}
