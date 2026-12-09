"""issue #52 層 2 — migration merge をトリガに replica propagation task を自動生成する。

層 1 (配る中身の検証済み性) は docs/notes/replica-ddl-propagation.md の強制クラス
定義 + scripts/replica_schema_audit.sh。この module はそのテンプレートを機械生成
するだけで、手順を発明しない。0151 の実害 (生成器 = 人間は正しく動いたのに、
配られた手順から台帳の段が抜けて CRIT ×41 + vnext 全停止) の根治は「生成器を
作ること」ではなく「テンプレの完全性 — 特に台帳段 — を機械速度で保証すること」。

検知点は canonical の lifespan (deploy 経路は必ずここを通る — issue #52 の提案
どおり)。`alembic upgrade head` の前後で `kura_alembic_version` を比較し、進んで
いれば新 revision を列挙する。

2026-11-29 (kuralead, 案 a): 依頼先だった broker は退役しており、依頼は毎回
失敗して誰にも届いていなかった (0221 の台帳は手で進めた)。いまは:
  * 全 revision が `REPLICA_DDL = None` なら、canonical が replica の台帳を ssh で
    自分で進める。進める前に replica の現在値が区間の始点 (pre_head) であることを
    確かめ、終点に既に居れば何もしない (replica の self-stamp 済み)。それ以外の位置
    なら止める。
  * DDL を持つ / 未宣言の revision があれば何も当てず、「要手動伝播」として記録する。
結果は ~/.local/state/kura/replica-propagation.json に残り、fleet health
(api/services/lifecycle_health.py) が読む。

REPLICA_DDL の宣言契約 (0153 以降は pre-commit が宣言必須を強制):
    REPLICA_DDL: str | None
      None = publisher-only (replica は台帳 stamp のみ)
      str  = replica に先行適用すべき DDL。「apply が強制するクラス」のみ —
             列の追加/削除/型、CHECK、NOT NULL、PK/UNIQUE (runbook の表)。
    未宣言 (属性なし) = 0153 より前の世代。**黙って stamp 扱いにしない** —
    task 本文に手動分類の必要を明記する (fail-loud)。

fail 方針: replica に届かなくても kura-api の起動は止めない (replication 自体は
publisher-only なら安全)。stamp は起動とは別の thread で走る。DDL を持つ revision は
ERROR で残す — その窓は apply crash-loop になりうる (#52)。
"""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

_log = logging.getLogger("kura.replica_propagation")

import json
import os
import shlex
import threading
import time

STATE_FILE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "kura" / "replica-propagation.json"
RUNBOOK = "docs/notes/replica-ddl-propagation.md"

_UNDECLARED = object()

#: publication のメンバー表の snapshot。SoT は publication 自身で、この file は
#: DB を持たない場所 (pre-commit) でも宣言ゲートが走るために在る。live との一致は
#: tests/test_replica_ddl_declaration.py が検査する。
PUBLISHED_TABLES_FILE = Path(__file__).resolve().parent / "replica_published_tables.txt"

# 「replica に無いと apply が壊れるクラス」だけを見る。index は replica local な
# ので落ちても apply は壊れない — 入れると偽陽性でゲートが無視されるようになる。
_OP_TABLE_ARG = re.compile(
    r"op\.(create_table|drop_table|rename_table|add_column|drop_column|alter_column)"
    r"\(\s*[\"']([a-z_0-9]+)[\"']")
_RAW_ALTER = re.compile(
    r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-z_0-9]+)\s+"
    r"(?=.*\b(?:ADD\s+COLUMN|DROP\s+COLUMN|ALTER\s+COLUMN|ADD\s+CONSTRAINT"
    r"|DROP\s+CONSTRAINT|SET\s+NOT\s+NULL))", re.I | re.S)
_RAW_CREATE = re.compile(r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_0-9]+)", re.I)


def published_tables(path: Path | None = None) -> set[str]:
    """複製対象のテーブル名。file が無いのは「複製が無い」ではないので raise する。"""
    p = path or PUBLISHED_TABLES_FILE
    return {ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")}


def shape_changing_tables(source: str) -> set[str]:
    """migration の本体 (upgrade 以降) が形を変えているテーブル名。

    docstring の散文は読まない — 「replication について」節で表名を語っただけの
    migration を塞ぐと、ゲートは即座に無視される側に回る (0148/0150 の教訓)。
    """
    i = source.find("def upgrade")
    body = source[i:] if i >= 0 else source
    found = {m.group(2) for m in _OP_TABLE_ARG.finditer(body)}
    found |= {m.group(1) for m in _RAW_ALTER.finditer(body)}
    found |= {m.group(1) for m in _RAW_CREATE.finditer(body)}
    return found


def contradicts_publisher_only(source: str, published: set[str]) -> set[str]:
    """`REPLICA_DDL = None` と宣言しながら複製対象の形を変えている表を返す。

    issue #60 の self-stamp はこの宣言だけを信じて replica の台帳を進める。宣言が
    嘘だと replica は「列の無い最新」になり、台帳一致の監視は green のまま、
    publisher から行が届いた瞬間に apply worker が crash-loop する — 誤りが
    最も遅く、最も分かりにくい形で出る。宣言の存在ではなく**中身**を検査する。
    """
    m = re.search(r"^REPLICA_DDL\s*(?::[^=]*)?=\s*(.+)$", source, re.M)
    if not m or m.group(1).strip() != "None":
        return set()
    return shape_changing_tables(source) & published


def _numeric(rev: str | None) -> int | None:
    try:
        return int(rev) if rev is not None else None
    except (TypeError, ValueError):
        return None


def collect_new_revisions(pre_head: str, post_head: str) -> list[tuple[str, object]]:
    """(revision, REPLICA_DDL 宣言) を昇順で返す。宣言なしは _UNDECLARED。

    kura の revision は 4 桁連番 (vnext_runner._schema_drift_verdict と同じ前提)。
    連番でない revision が挟まっていたら例外 — 黙って読み飛ばすと「配ったつもり」
    が生まれる。
    """
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    pre_n, post_n = _numeric(pre_head), _numeric(post_head)
    if pre_n is None or post_n is None:
        raise ValueError(f"non-numeric revision bounds: {pre_head!r} -> {post_head!r}")
    sd = ScriptDirectory.from_config(Config("alembic.ini"))
    out: list[tuple[str, object]] = []
    for script in sd.walk_revisions():
        n = _numeric(script.revision)
        if n is None:
            raise ValueError(f"non-numeric revision in chain: {script.revision!r}")
        if pre_n < n <= post_n:
            out.append((script.revision,
                        getattr(script.module, "REPLICA_DDL", _UNDECLARED)))
    out.sort(key=lambda t: int(t[0]))
    return out


def all_publisher_only(revisions: list[tuple[str, object]]) -> bool:
    """issue #60: この revision 群は replica の台帳 self-stamp だけで済むか。

    **明示的な `REPLICA_DDL = None` 宣言のみ**を publisher-only と数える —
    未宣言 (_UNDECLARED) は「分類されていない」であって「DDL 不要」ではない
    (P4: 未判定と既定値を区別する)。空リストは「進める先が無い」= False。
    """
    return bool(revisions) and all(decl is None for _, decl in revisions)


def stamp_sql(pre_head: str, post_head: str) -> str:
    """Advance the replica's ledger from pre_head to post_head, or confirm it is already there.

    Anywhere else (an intermediate revision self-stamped by the replica's own checkout, or a
    ledger ahead) raises: a bare `UPDATE ... WHERE version_num = pre` would match 0 rows and
    psql would still exit 0 (issue #60)."""
    for rev in (pre_head, post_head):
        if not re.fullmatch(r"[0-9]{4}", rev or ""):
            raise ValueError(f"revision must be 4 digits: {rev!r}")
    return f"""DO $$
DECLARE cur text;
BEGIN
  SELECT version_num INTO cur FROM kura_alembic_version;
  IF cur = '{post_head}' THEN RETURN; END IF;
  IF cur IS DISTINCT FROM '{pre_head}' THEN
    RAISE EXCEPTION 'replica ledger is at %, expected {pre_head} (or already {post_head})', cur;
  END IF;
  UPDATE kura_alembic_version SET version_num = '{post_head}' WHERE version_num = '{pre_head}';
END $$;"""


# Runs on the replica: splits api/env's DATABASE_URL into libpq's PG* environment and runs psql, so no connection
# string — and no password — is ever in a command line (`ps` shows argv to every user; kura#43 item 3,
# tests/test_no_dsn_on_a_command_line.py). A password still in the URL (until #224 moves every node to ~/.pgpass) goes
# into a private temporary pgpass file named by PGPASSFILE and is removed afterwards; without one, psql reads ~/.pgpass.
_REMOTE_PSQL = r"""
import os, subprocess, sys, tempfile, urllib.parse
url = next(l.split("=", 1)[1].strip().strip('"').strip("'") for l in open("api/env") if l.startswith("DATABASE_URL="))
u = urllib.parse.urlsplit(url.replace("+asyncpg", ""))
host, port, user, db = u.hostname or "", str(u.port or 5432), urllib.parse.unquote(u.username or ""), u.path.lstrip("/")
env = dict(os.environ, PGHOST=host, PGPORT=port, PGUSER=user, PGDATABASE=db)
secret = urllib.parse.unquote(u.password or "")
fd, passfile = tempfile.mkstemp(prefix="kura-pgpass-")
try:
    if secret:
        os.write(fd, ":".join([host, port, db, user, secret]).encode() + b"\n")
        env["PGPASSFILE"] = passfile
    os.close(fd)
    sys.exit(subprocess.run(["psql", "-v", "ON_ERROR_STOP=1", "-XAtq", "-c", sys.argv[1],
                             "-c", "SELECT version_num FROM kura_alembic_version"], env=env).returncode)
finally:
    os.unlink(passfile)
"""


def remote_command(sql: str) -> str:
    """Run on the replica as its own kura user: psql against its api/env DATABASE_URL, the URL passed in the environment
    (never argv)."""
    return f"cd ~/kura && python3 -c {shlex.quote(_REMOTE_PSQL)} {shlex.quote(sql)}"


def replica_hosts(path: Path | None = None) -> list[str]:
    if path is None:
        from api.node_declaration import path as _declaration_path
        path = _declaration_path()
    try:
        return list(json.loads(path.read_text())["canonical"].get("read_replicas") or [])
    except (OSError, ValueError, KeyError):
        return []


def _record(state_path: Path, doc: dict) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1))
    os.replace(tmp, state_path)


def _replicas_at(post_head: str, hosts, run) -> bool:
    """Every replica's ledger already reads post_head (False when there is none or one is unreadable)."""
    hosts = replica_hosts() if hosts is None else hosts
    if not hosts:
        return False
    for host in hosts:
        try:
            out = run(["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, remote_command("SELECT 1")],
                      capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return False
        lines = (getattr(out, "stdout", None) or "").strip().splitlines()
        if getattr(out, "returncode", 1) or not lines or lines[-1] != post_head:
            return False
    return True


def propagate(pre_head: str, post_head: str, *, revisions=None, hosts=None, run=subprocess.run,
              state_path: Path = STATE_FILE, now=time.time) -> dict:
    """Stamp the replica ledger for a publisher-only range; record what needs a person otherwise."""
    revisions = collect_new_revisions(pre_head, post_head) if revisions is None else revisions
    doc = {"schema": "kura-replica-propagation/1", "at": int(now()), "pre": pre_head, "post": post_head,
           "revisions": [rev for rev, _ in revisions], "runbook": RUNBOOK, "replicas": []}
    if not revisions:
        return doc
    manual = [rev for rev, decl in revisions if decl is not None]
    if manual and _replicas_at(post_head, hosts, run):
        # The runbook's order was kept (replica DDL, its ledger, then primary): nothing is left to do.
        # kura_api_reload.py only restarts the canonical API for such a range after checking this.
        doc.update(state="stamped", manual_revisions=manual, applied_ahead=True,
                   replicas=[{"host": h, "state": "stamped"} for h in (replica_hosts() if hosts is None else hosts)])
        _record(state_path, doc)
        return doc
    if manual:
        doc["state"] = "needs_manual"
        doc["manual_revisions"] = manual
        _log.error("replica propagation NEEDS A PERSON (%s -> %s): revisions %s carry replica DDL or are "
                   "undeclared — apply them on the replica first, then the ledger (%s)",
                   pre_head, post_head, manual, RUNBOOK)
        _record(state_path, doc)
        return doc
    sql = stamp_sql(pre_head, post_head)
    for host in (replica_hosts() if hosts is None else hosts):
        row = {"host": host}
        try:
            out = run(["ssh", "-n", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, remote_command(sql)],
                      capture_output=True, text=True, timeout=60)
            ledger = (out.stdout or "").strip().splitlines()[-1:] or [""]
            if out.returncode == 0 and ledger[0] == post_head:
                row["state"] = "stamped"
            else:
                row.update(state="refused", detail=((out.stderr or "") + (out.stdout or "")).strip()[-300:])
        except (OSError, subprocess.SubprocessError) as exc:
            row.update(state="unreachable", detail=f"{type(exc).__name__}: {exc}"[:300])
        doc["replicas"].append(row)
        (_log.warning if row["state"] == "stamped" else _log.error)(
            "replica ledger %s on %s (%s -> %s)%s", row["state"], host, pre_head, post_head,
            "" if row["state"] == "stamped" else f": {row.get('detail')}")
    states = {r["state"] for r in doc["replicas"]}
    doc["state"] = "stamped" if states == {"stamped"} else ("no_replica" if not states else "attention")
    _record(state_path, doc)
    return doc


def dispatch_propagation(pre_head: str, post_head: str) -> bool:
    """Called from the lifespan after an upgrade; runs beside startup, never blocks it."""
    def work():
        try:
            propagate(pre_head, post_head)
        except Exception as e:  # noqa: BLE001 — never stops kura-api; recorded for fleet health
            _log.error("replica propagation failed (%s -> %s): %s — see %s", pre_head, post_head, e, RUNBOOK)
            try:
                _record(STATE_FILE, {"schema": "kura-replica-propagation/1", "at": int(time.time()),
                                     "pre": pre_head, "post": post_head, "state": "failed",
                                     "detail": f"{type(e).__name__}: {e}"[:300], "runbook": RUNBOOK})
            except OSError:
                pass
    threading.Thread(target=work, name="replica-propagation", daemon=True).start()
    return True
