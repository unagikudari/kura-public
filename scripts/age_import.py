#!/usr/bin/env python3
"""One-time move of the age questions that live outside the database into 0235's tables (#194,
docs/notes/age-question-design.md §3 and §8). Run on primary after 0235 is applied.

  posts       every list the tag-findings declaration (AGE_SOURCES.json) marks "age" and every unanswered member of a
              child review set (withdrawn sets excepted) becomes an age_question (reason 'migrated', the file or set in
              evidence). Its asked_at is when it existed — a set's created_at, a file's mtime — but never after the
              post's first owner answer, because that answer was given to it.
  characters  kura-comfy's characters.json (and its '# minor' wildcard lines): an entry whose reason records the owner's
              own words and date becomes a character_age_answer; every other fact (canon text, design sheet, not human,
              automatic guess, adult_confirmed, '# minor') becomes a character_age_question's evidence.

Everything runs in one transaction. Without --apply it rolls back after printing: what it would insert, and the old
gate (api/services/age_pending.pending) against the new one (age_state, plus the machine `child` tag the old gate kept)
— every post the two disagree on, by why. With --apply it commits only when the only differences are the ones the
design accepted (an owner 'uncertain' now keeps a post out). Idempotent: questions already present are not added again.

  scripts/age_import.py [--characters PATH/characters.json] [--apply] [--accept-posts ID,ID]
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

OWNER_WORDS = re.compile(r"owner|オーナー")
DATE = re.compile(r"(20\d\d)-(\d\d)-(\d\d)|(?<![\d-])(\d{1,2})-(\d{1,2})(?!\d)")
MIGRATION_OWNER = 2   # owner@gmail.com: the account the owner answers from (every owner answer and pin so far)


def owner_ruling(reason: str):
    """(answered_at or None) when the reason records the owner's own ruling, else None-tuple."""
    if not reason or not OWNER_WORDS.search(reason):
        return False, None
    m = DATE.search(reason)
    when = None
    if m and m.group(1):
        when = dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=dt.timezone(dt.timedelta(hours=9)))
    elif m:
        when = dt.datetime(2026, int(m.group(4)), int(m.group(5)), tzinfo=dt.timezone(dt.timedelta(hours=9)))
    return True, when


def classify_characters(path: Path):
    """[(key, label, answer|None, evidence)] — answer = (verdict, reason, answered_at) only for the owner's rulings."""
    doc = json.loads(path.read_text())
    minor_lines = {p.stem for p in path.parent.glob("*.txt") if re.search(r"^#\s*minor\b", p.read_text(errors="replace"), re.M)}
    out = []
    for key, v in sorted(doc.items()):
        reason = (v.get("minor_reason") or "").strip()
        is_owner, when = owner_ruling(reason)
        evidence = {k: v[k] for k in ("minor", "adult_confirmed") if v.get(k) is not None}
        if reason:
            evidence["reason"] = reason
            if reason.startswith("自動判定"):
                evidence["kind"] = "automatic_guess"
        if key in minor_lines:
            evidence["minor_line"] = True
        evidence["from"] = "kura-comfy:custom_wildcards/chara/characters.json"
        answer = None
        if is_owner and not v.get("minor"):
            answer = ("not_minor", reason, when)
        elif is_owner and v.get("minor"):
            answer = ("minor", reason, when)
        out.append((key, v.get("label") or key, answer, evidence))
    return out


NEW_GATE = """
SELECT post_id FROM age_state WHERE state IN ('pending','child','unknown') AND post_id = ANY(:ids)
UNION
SELECT pt.post_id FROM post_tag pt JOIN tag_name tn ON tn.tag_id = pt.tag_id AND tn.ord = 0 AND tn.name = 'child'
 WHERE pt.post_id = ANY(:ids)
"""


async def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--characters", type=Path)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--accept-posts", default="",
                    help="comma-separated posts the new gate may newly exclude, as decided by a lead after a dry run "
                         "(e.g. a 'not a child' pin that was not the owner's — kuralead 12-05: 601450, 1141067)")
    args = ap.parse_args(argv)

    from sqlalchemy import text
    from api.db.session import async_session
    from api.services import age_pending as old

    root = old.findings_dir()
    declared = json.loads((root / old.DECLARATION).read_text())
    withdrawn = old.read_withdrawn(root)
    report = {"apply": args.apply}
    async with async_session() as db:
        before = await old.pending(db, root)          # the old gate, read before anything moves
        if not before["complete"]:
            raise SystemExit(f"the old gate is incomplete (unclassified/unreadable/missing) — fix that first: "
                             f"{before['unclassified']} {before['unreadable']} {before['missing']}")
        old_set = set(before["post_ids"])

        # posts: lists from files
        rows = []
        for name in sorted(n for n, k in declared.items() if k == "age"):
            path = root / name
            raw = path.read_text()
            ids, how = old.ids_in(json.loads(raw) if name.endswith(".json") else raw)
            mtime = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc)
            rows += [(i, {"from": f"tag-findings/{name}", "read_as": how}, mtime) for i in sorted(ids)]
        # posts: unanswered members of child sets (withdrawn sets excepted; retired ones stay, owner 12-05)
        for post_id, sha, created in (await db.execute(text("""
                SELECT m.post_id, m.queue_sha256, q.created_at FROM tagger_review_set_member m
                JOIN tagger_review_set q USING (queue_sha256)
                JOIN tag_name tn ON tn.tag_id = q.tag_id AND tn.ord = 0 AND tn.name = 'child'
                WHERE NOT EXISTS (SELECT 1 FROM tagger_review_member_answer e
                                  WHERE e.queue_sha256 = m.queue_sha256 AND e.post_id = m.post_id)
                  AND m.queue_sha256 <> ALL(CAST(:w AS text[]))"""), {"w": sorted(withdrawn)})).all():
            rows.append((post_id, {"review_set": sha}, created))

        await db.execute(text("CREATE TEMP TABLE _q (post_id int, evidence jsonb, asked_at timestamptz) ON COMMIT DROP"))
        if rows:
            await db.execute(text("INSERT INTO _q SELECT * FROM unnest(CAST(:p AS int[]), CAST(:e AS jsonb[]), CAST(:t AS timestamptz[]))"),
                             {"p": [r[0] for r in rows], "e": [json.dumps(r[1]) for r in rows], "t": [r[2] for r in rows]})
        inserted = (await db.execute(text("""
            INSERT INTO age_question (post_id, reason, evidence, note, via, asked_at)
            SELECT q.post_id, 'migrated', q.evidence, '', 'migration',
                   least(q.asked_at, coalesce((SELECT min(a.answered_at) FROM age_answer a WHERE a.post_id = q.post_id), q.asked_at))
              FROM _q q JOIN post p ON p.id = q.post_id
             WHERE NOT EXISTS (SELECT 1 FROM age_question x WHERE x.post_id = q.post_id AND x.via = 'migration'
                               AND x.evidence = q.evidence)
            RETURNING id"""))).all()
        report["post_questions"] = {"from_files_and_sets": len(rows), "inserted": len(inserted),
                                    "posts": len({r[0] for r in rows})}

        # the comparison: every post either gate could exclude
        ids = sorted(old_set | {r[0] for r in rows}
                     | set((await db.execute(text("SELECT post_id FROM age_state"))).scalars().all()))
        new_set = set((await db.execute(text(NEW_GATE), {"ids": ids})).scalars().all())
        states = dict((await db.execute(text("SELECT post_id, state FROM age_state WHERE post_id = ANY(:ids)"), {"ids": ids})).all())
        only_new = sorted(new_set - old_set)
        only_old = sorted(old_set - new_set)
        why_new = {}
        for i in only_new:
            why_new.setdefault(states.get(i, "child_tag"), []).append(i)
        report["gate"] = {"old": len(old_set), "new": len(new_set & set(ids)),
                          "only_new_by_state": {k: {"count": len(v), "examples": v[:5]} for k, v in why_new.items()},
                          "only_old": {"count": len(only_old), "examples": only_old[:10],
                                       "states": {s: sum(1 for i in only_old if states.get(i) == s) for s in set(states.get(i) for i in only_old)}}}
        decided = {int(x) for x in args.accept_posts.split(",") if x.strip()}
        report["gate"]["accepted_by_decision"] = sorted(decided & set(only_new))
        accepted = not only_old and all(s == "unknown" or i in decided for s, ids_ in why_new.items() for i in ids_)

        if args.characters:
            chars = classify_characters(args.characters)
            await db.execute(text("INSERT INTO kura_character (key, label) SELECT * FROM unnest(CAST(:k AS text[]), CAST(:l AS text[])) "
                                  "ON CONFLICT (key) DO NOTHING"), {"k": [c[0] for c in chars], "l": [c[1] for c in chars]})
            n_q = n_a = 0
            for key, _label, answer, evidence in chars:
                done = (await db.execute(text("SELECT 1 FROM character_age_question WHERE character_key = :k AND via = 'migration'"),
                                         {"k": key})).first()
                if done:
                    continue
                # the question existed before the owner's answer to it — date it no later, or the answer reads as stale
                await db.execute(text("INSERT INTO character_age_question (character_key, evidence, via, asked_at) "
                                      "VALUES (:k, CAST(:e AS jsonb), 'migration', coalesce(:t, now()))"),
                                 {"k": key, "e": json.dumps(evidence, ensure_ascii=False), "t": answer[2] if answer else None})
                n_q += 1
                if answer:
                    await db.execute(text("SELECT character_age_answer_record(:k, :v, :r, NULL, :u, 'migration', :t)"),
                                     {"k": key, "v": answer[0], "r": answer[1], "u": MIGRATION_OWNER, "t": answer[2]})
                    n_a += 1
            states = dict((await db.execute(text("SELECT state, count(*) FROM character_age GROUP BY 1"))).all())
            report["characters"] = {"rows": len(chars), "questions": n_q, "owner_answers": n_a, "state": states,
                                    "answered": [c[0] for c in chars if c[2]],
                                    "minor_marked_not_answered": [c[0] for c in chars if c[3].get("minor") and not c[2]]}

        report["accepted"] = accepted
        if args.apply and accepted:
            await db.commit()
            report["committed"] = True
        else:
            await db.rollback()
            report["committed"] = False
    print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    return 0 if (accepted or not args.apply) else 1


if __name__ == "__main__":
    sys.path.insert(0, str(REPO))
    from ops.install.node_files import node_file  # kura #91: api/env from the main checkout, also from a worktree
    _env = node_file("api/env")
    for line in _env.read_text().splitlines() if _env.exists() else []:
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"'))
    sys.exit(asyncio.run(main()))
