"""Node roles and settings in the DB (#197, 0256): the export in nodes.json's shape, the one-time import, and the
check a setting's value passes (schema/node_settings.json, one JSON Schema per key, kept in git).

The declaration's parts map to the tables like this:
  nodes.<machine>.<key>          kura_node_setting (machine, key), in the file's order (ord)
  canonical.host                 the machine with the role 'canonical'
  canonical.read_replicas        the machines with the role 'replica', in node order
  canonical.<other>, _doc, …     kura_node_document ('canonical.<other>', '_doc', 'template')
A retired node is not exported.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "schema" / "node_settings.json"
CANONICAL_FROM_ROLES = ("host", "read_replicas")


@lru_cache(maxsize=1)
def schemas() -> dict:
    return json.loads(SCHEMA.read_text())["keys"]


def check_value(key: str, value) -> str | None:
    """Why the value is refused, or None. An unknown key is refused: its shape goes into git first."""
    import jsonschema
    s = schemas().get(key)
    if s is None:
        return f"no schema for {key!r}: add it to schema/node_settings.json first"
    try:
        jsonschema.validate(value, s)
    except jsonschema.ValidationError as exc:
        return f"{key}: {exc.message}"[:300]
    return None


async def export(db) -> dict:
    """The declaration in nodes.json's shape, from the tables."""
    docs = (await db.execute(text("SELECT key, value FROM kura_node_document ORDER BY ord"))).all()
    nodes = (await db.execute(text("SELECT machine FROM kura_node WHERE retired_at IS NULL ORDER BY ord"))).scalars().all()
    roles = (await db.execute(text("SELECT machine, role FROM kura_node_role"))).all()
    rows = (await db.execute(text("SELECT s.machine, s.key, s.value FROM kura_node_setting s JOIN kura_node n USING "
                                  "(machine) WHERE n.retired_at IS NULL ORDER BY n.ord, s.ord"))).all()
    out: dict = {}
    canonical: dict = {}
    for k, v in docs:
        if k.startswith("canonical."):
            canonical[k.split(".", 1)[1]] = v
        else:
            out[k] = v
    host = next((m for m, r in roles if r == "canonical"), None)
    if host is not None or canonical:
        replicas = {m for m, r in roles if r == "replica"}
        canonical |= {"host": host, "read_replicas": [m for m in nodes if m in replicas]}
        out["canonical"] = canonical
    out["nodes"] = {m: {} for m in nodes}
    for m, k, v in rows:
        out["nodes"][m][k] = v
    return out


def import_statements(doc: dict, relation: dict[str, str], *, by: str, why: str, task: int) -> list[tuple[str, dict]]:
    """(sql, params) that load a nodes.json document into empty tables."""
    out: list[tuple[str, dict]] = []
    j = json.dumps
    order = 0
    for k, v in doc.items():
        if k in ("nodes", "canonical"):
            continue
        out.append(("INSERT INTO kura_node_document (key, value, ord) VALUES (:k, CAST(:v AS jsonb), :o)",
                    {"k": k, "v": j(v), "o": order})); order += 1
    canonical = doc.get("canonical") or {}
    for k, v in canonical.items():
        if k not in CANONICAL_FROM_ROLES:
            out.append(("INSERT INTO kura_node_document (key, value, ord) VALUES (:k, CAST(:v AS jsonb), :o)",
                        {"k": f"canonical.{k}", "v": j(v), "o": order})); order += 1
    for i, (m, settings) in enumerate(doc["nodes"].items()):
        out.append(("INSERT INTO kura_node (machine, review_relation, ord) VALUES (:m, :r, :o)",
                    {"m": m, "r": relation.get(m, "unlisted"), "o": i}))
        for n, (k, v) in enumerate(settings.items()):
            p = {"m": m, "k": k, "v": j(v), "o": n, "b": by, "w": why, "t": task}
            out.append(("INSERT INTO kura_node_setting (machine, key, value, ord, revision, set_by, why, task_id) "
                        "VALUES (:m, :k, CAST(:v AS jsonb), :o, 1, :b, :w, :t)", p))
            out.append(("INSERT INTO kura_node_setting_history (machine, key, value, ord, revision, set_by, set_at, why, "
                        "task_id) VALUES (:m, :k, CAST(:v AS jsonb), :o, 1, :b, now(), :w, :t)", p))
    if canonical.get("host"):
        out.append(("INSERT INTO kura_node_role (machine, role) VALUES (:m, 'canonical')", {"m": canonical["host"]}))
    for m in canonical.get("read_replicas") or []:
        out.append(("INSERT INTO kura_node_role (machine, role) VALUES (:m, 'replica')", {"m": m}))
    return out


def review_relations(registry: Path) -> dict[str, str]:
    """{machine: relation} from Review's registry/machines.json (relation) and owned-machines.json (review)."""
    out: dict[str, str] = {}
    for name, field in (("owned-machines.json", "review"), ("machines.json", "relation")):
        p = registry / name
        if not p.exists():
            continue
        d = json.loads(p.read_text())
        rows = d.get("machines", d)
        items = rows.items() if isinstance(rows, dict) else ((r.get("name"), r) for r in rows)
        for m, r in items:
            if isinstance(r, dict) and r.get(field) and not str(m).startswith("_"):
                out[m] = r[field]
    return out
