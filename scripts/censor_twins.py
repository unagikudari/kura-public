#!/usr/bin/env python3
"""Censored twins: find candidates, take in the VLM's verdicts, archive what was verified.

Owner 2026-11-29: a censored image whose uncensored version is in Kura is kept as an
archived original (post_archive, migration 0229) — not listed, linked from the
uncensored twin. A perceptual-hash match is only a candidate: AI images collide often, and
situation variants (cum / no cum, clothes, expression, a second person) were once taken for
censor pairs. A pair counts only after the local VLM says "identical except the censoring"
(run by primary-cc-2), and a batch is archived only after kuralead looked at ~20 of its pairs.

  candidates   read-only; one JSONL line per censored post with its closest uncensored
               near-duplicate by the same artist (shared artist tag)
  calibration  read-only; the confirmed censor_pair rows in the same shape, half of them with
               the two sides swapped, to measure the VLM before trusting it
  import       the VLM's verdict JSONL -> censor_twin_batch + censor_twin_verdict, verified
               pairs into censor_pair (method vlm-v1, confirmed=false), and a sheet of 20
               random verified pairs for kuralead (never for the owner)
  import-findings
               the same for primary-cc-2's findings file (tag-findings/censor-twins-*.json): only
               its "archive" list counts; every other key is evidence, not a decision
  accept       after kuralead's look: the batch's verified pairs become post_archive rows
  status       counts per batch

Verdict line (from the VLM runner), keyed by the candidate pair:
  {"censored_post_id": 1, "uncensored_post_id": 2,
   "verdict": "identical_except_censoring" | "situation_variant" | "different" | "unsure",
   "censored_side": "censored" | "uncensored" | "both" | "neither",
   "other_differences": "...", "model": "...", "prompt_version": "..."}
A pair is verified only when verdict is identical_except_censoring AND censored_side is
"censored" (the VLM found the mosaic on the side the tags say).

DB: DATABASE_URL from api/env (canonical, primary). Usage examples:
  censor_twins.py candidates --artist haniodon --out ~/censor-twins/haniodon-1.jsonl
  censor_twins.py import --batch haniodon-1 --candidates ...jsonl --verdicts ...jsonl \\
      --verifier primary-cc-2:qwen2.5-vl --sheet ~/censor-twins/haniodon-1-sample.png
  censor_twins.py accept --batch haniodon-1 --by kuralead
"""
from __future__ import annotations

import argparse
import io
import json
import os
import random
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

DETECTOR_VERSION = "phash-band-artist/1"
MARKERS = ("censored", "mosaic_censoring", "bar_censor")
VERIFIED = ("identical_except_censoring", "censored")
SAMPLE = 20

HAMMING = ("bit_count(('x'||encode(c.perceptual_hash,'hex'))::bit(64) "
           "# ('x'||encode(u.perceptual_hash,'hex'))::bit(64))")

# One line per censored post: its closest uncensored near-duplicate carrying the same
# artist tag. Posts already archived or already in a censor pair are skipped.
CANDIDATES = f"""
WITH art AS (
    SELECT pt.post_id FROM post_tag pt JOIN tag_name n ON n.tag_id=pt.tag_id
    WHERE n.name = %(artist)s
), marked AS (
    SELECT DISTINCT pt.post_id FROM post_tag pt JOIN tag_name n ON n.tag_id=pt.tag_id
    WHERE n.name = ANY(%(markers)s) AND pt.post_id IN (SELECT post_id FROM art)
)
SELECT DISTINCT ON (c.id) c.id, u.id, {HAMMING} AS distance,
       c.image_width, c.image_height, u.image_width, u.image_height, c.source, u.source
FROM post c
JOIN marked m ON m.post_id=c.id
JOIN post u ON u.perceptual_hash_bands && c.perceptual_hash_bands AND u.id<>c.id
WHERE c.status='ok' AND u.status='ok' AND c.type='image' AND u.type='image'
  AND u.id IN (SELECT post_id FROM art) AND u.id NOT IN (SELECT post_id FROM marked)
  AND {HAMMING} <= %(max_distance)s
  AND NOT EXISTS (SELECT 1 FROM post_archive a WHERE a.post_id=c.id)
  AND NOT EXISTS (SELECT 1 FROM censor_pair p WHERE p.censored_post_id=c.id)
ORDER BY c.id, distance, (c.image_width=u.image_width AND c.image_height=u.image_height) DESC, u.id
"""


def connect():
    import psycopg2
    env = (REPO / "api" / "env").read_text() if (REPO / "api" / "env").exists() else ""
    url = os.environ.get("DATABASE_URL") or next(
        (line.split("=", 1)[1].strip() for line in env.splitlines() if line.startswith("DATABASE_URL=")), "")
    if not url:
        raise SystemExit("DATABASE_URL is not set (api/env or the environment)")
    return psycopg2.connect(re.sub(r"\+asyncpg", "", url))


def candidate_line(row):
    cid, uid, distance, cw, ch, uw, uh, csrc, usrc = row
    return {"censored_post_id": cid, "uncensored_post_id": uid, "distance": distance,
            "same_size": (cw, ch) == (uw, uh),
            "censored": {"width": cw, "height": ch, "source": csrc,
                         "content": f"/api/post/{cid}/content"},
            "uncensored": {"width": uw, "height": uh, "source": usrc,
                           "content": f"/api/post/{uid}/content"},
            "detector_version": DETECTOR_VERSION}


def write_jsonl(path, lines):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as out:
        for line in lines:
            out.write(json.dumps(line, ensure_ascii=False) + "\n")
    return path


def read_jsonl(path):
    with Path(path).expanduser().open() as f:
        return [json.loads(line) for line in f if line.strip()]


def cmd_candidates(args):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(CANDIDATES, {"artist": args.artist, "markers": list(MARKERS),
                                 "max_distance": args.max_distance})
        lines = [candidate_line(r) for r in cur.fetchall()]
    if args.limit:
        lines = lines[:args.limit]
    for line in lines:
        line["scope"] = f"artist:{args.artist}"
    path = write_jsonl(args.out, lines)
    print(f"{len(lines)} candidates -> {path}")


def cmd_calibration(args):
    rng = random.Random(args.seed)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("""SELECT p.censored_post_id, p.uncensored_post_id, p.method FROM censor_pair p
                       WHERE p.confirmed ORDER BY p.id""")
        rows = cur.fetchall()
    lines = []
    for cid, uid, method in rows:
        swapped = rng.random() < 0.5
        first, second = (uid, cid) if swapped else (cid, uid)
        # Presented as (censored, uncensored) like a candidate; when swapped the VLM must
        # answer censored_side="uncensored" — the check that it reads the image, not the slot.
        lines.append({"censored_post_id": first, "uncensored_post_id": second,
                      "expected": {"verdict": "identical_except_censoring",
                                   "censored_side": "uncensored" if swapped else "censored"},
                      "source": f"censor_pair:{method}",
                      "censored": {"content": f"/api/post/{first}/content"},
                      "uncensored": {"content": f"/api/post/{second}/content"}})
    path = write_jsonl(args.out, lines)
    print(f"{len(lines)} calibration pairs ({sum(l['expected']['censored_side'] == 'uncensored' for l in lines)}"
          f" swapped) -> {path}")


def verified(verdict):
    return (verdict.get("verdict"), verdict.get("censored_side")) == VERIFIED


def judge(candidates, verdicts):
    """Join verdicts to the candidates of this batch; verdicts for other pairs are refused."""
    known = {(c["censored_post_id"], c["uncensored_post_id"]) for c in candidates}
    out = {}
    for v in verdicts:
        key = (v.get("censored_post_id"), v.get("uncensored_post_id"))
        if key not in known:
            raise SystemExit(f"verdict for a pair that is not in this batch's candidates: {key}")
        out[key] = v
    return out


def _view_images(cur, ids):
    """Display bytes by post id, read from the rendition store (or post.data)."""
    from api.services.renditions import path_for
    cur.execute("""SELECT r.post_id, o.sha256, o.mime FROM post_rendition r
                   JOIN rendition_object o USING (sha256) WHERE r.kind='view' AND r.post_id=ANY(%s)""",
                (list(ids),))
    got = {}
    for pid, sha, mime in cur.fetchall():
        path = path_for(bytes(sha), mime)
        if path.exists():
            got[pid] = path.read_bytes()
    missing = [i for i in ids if i not in got]
    if missing:
        cur.execute("SELECT id, data FROM post WHERE id=ANY(%s) AND data IS NOT NULL", (missing,))
        got.update({pid: bytes(data) for pid, data in cur.fetchall()})
    return got


def sample_sheet(cur, pairs, path, width=360):
    """Both images side by side, ids above; for kuralead's look, never for the owner."""
    from PIL import Image, ImageDraw
    from api.services.image_formats import open_image
    images = _view_images(cur, [i for pair in pairs for i in pair])
    rows = []
    for cid, uid in pairs:
        tiles = []
        for pid in (cid, uid):
            data = images.get(pid)
            if data is None:
                tiles.append(Image.new("RGB", (width, width), "grey"))
                continue
            with open_image(io.BytesIO(data)) as im:
                im = im.convert("RGB")
                im.thumbnail((width, width))
                tiles.append(im.copy())
        rows.append((cid, uid, tiles))
    height = sum(max(t.height for t in tiles) + 24 for _, _, tiles in rows)
    sheet = Image.new("RGB", (width * 2 + 12, max(height, 1)), "white")
    draw, y = ImageDraw.Draw(sheet), 0
    for cid, uid, tiles in rows:
        draw.text((4, y + 4), f"censored #{cid}", fill="black")
        draw.text((width + 16, y + 4), f"uncensored #{uid}", fill="black")
        for x, tile in zip((0, width + 12), tiles):
            sheet.paste(tile, (x, y + 22))
        y += max(t.height for t in tiles) + 24
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(path)
    return path


def cmd_import(args):
    candidates = read_jsonl(args.candidates)
    verdicts = judge(candidates, read_jsonl(args.verdicts))
    ok = [key for key, v in verdicts.items() if verified(v)]
    scope = candidates[0].get("scope", "unknown") if candidates else "unknown"
    with connect() as conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO censor_twin_batch
                       (batch, scope, detector_version, candidates, verified, rejected, verifier)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (args.batch, scope, DETECTOR_VERSION, len(candidates), len(ok),
                     len(verdicts) - len(ok), args.verifier))
        for (cid, uid), v in verdicts.items():
            cur.execute("""INSERT INTO censor_twin_verdict
                           (batch, censored_post_id, uncensored_post_id, verified, verdict)
                           VALUES (%s, %s, %s, %s, %s)""",
                        (args.batch, cid, uid, verified(v), json.dumps(v, ensure_ascii=False)))
        for cid, uid in ok:
            add_pair(cur, cid, uid)
        conn.commit()
        sheet = None
        if args.sheet and ok:
            sheet = sample_sheet(cur, random.Random(args.batch).sample(ok, min(SAMPLE, len(ok))), args.sheet)
    unanswered = len(candidates) - len(verdicts)
    print(f"batch {args.batch}: {len(candidates)} candidates, {len(verdicts)} judged "
          f"({len(ok)} verified, {len(verdicts) - len(ok)} not), {unanswered} without a verdict")
    if sheet:
        print(f"sample of {min(SAMPLE, len(ok))} verified pairs for kuralead -> {sheet}")


# A verified pair joins censor_pair unconfirmed (one row per censored post: a censored post
# already paired keeps its pair). Spelled as NOT EXISTS: censor_pair is a table the
# conflict-target scan cannot follow, and its count of such sites is bounded.
ADD_PAIR = """INSERT INTO censor_pair (censored_post_id, uncensored_post_id, method, confirmed)
              SELECT %s, %s, 'vlm-v1', false
              WHERE NOT EXISTS (SELECT 1 FROM censor_pair WHERE censored_post_id=%s)"""


def add_pair(cur, cid, uid):
    cur.execute(ADD_PAIR, (cid, uid, cid))


def findings_pairs(findings):
    """(censored, uncensored, verdict) from a findings file's "archive" list only.

    The runner already kept the pairs its VLM judged identical except a mosaic on the
    censored side; each row is stored as that verdict with the runner's own fields."""
    rows = findings.get("archive")
    if not isinstance(rows, list):
        raise SystemExit('findings file has no "archive" list')
    out = {}
    for row in rows:
        cid, uid = row.get("censored_id"), row.get("uncensored_id")
        if type(cid) is not int or type(uid) is not int or cid == uid:
            raise SystemExit(f"archive row without two distinct post ids: {row}")
        out[(cid, uid)] = dict(row, verdict=VERIFIED[0], censored_side=VERIFIED[1])
    return out


def cmd_import_findings(args):
    findings = json.loads(Path(args.findings).expanduser().read_text())
    pairs = findings_pairs(findings)
    judged = findings.get("judged") if type(findings.get("judged")) is int else len(pairs)
    with connect() as conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO censor_twin_batch
                       (batch, scope, detector_version, candidates, verified, rejected, verifier)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (args.batch, args.scope, DETECTOR_VERSION, judged, len(pairs), judged - len(pairs),
                     args.verifier or str(findings.get("made") or "unknown")))
        for (cid, uid), v in pairs.items():
            cur.execute("""INSERT INTO censor_twin_verdict
                           (batch, censored_post_id, uncensored_post_id, verified, verdict)
                           VALUES (%s, %s, %s, true, %s)""",
                        (args.batch, cid, uid, json.dumps(v, ensure_ascii=False)))
            add_pair(cur, cid, uid)
        conn.commit()
        sheet = None
        if args.sheet and pairs:
            keys = sorted(pairs)
            sheet = sample_sheet(cur, random.Random(args.batch).sample(keys, min(SAMPLE, len(keys))), args.sheet)
    censored = len({cid for cid, _ in pairs})
    print(f"batch {args.batch}: {len(pairs)} archive pairs ({censored} censored posts) of {judged} judged")
    if sheet:
        print(f"sample of {min(SAMPLE, len(pairs))} pairs for kuralead -> {sheet}")


ACCEPT = """
INSERT INTO post_archive (post_id, archived_as, twin_post_id, pair_id, batch, decided_by)
SELECT v.censored_post_id, 'censored_twin', v.uncensored_post_id, p.id, v.batch, %(by)s
FROM censor_twin_verdict v
LEFT JOIN censor_pair p ON p.censored_post_id=v.censored_post_id AND p.uncensored_post_id=v.uncensored_post_id
WHERE v.batch=%(batch)s AND v.verified
  -- the twin must not itself be archived (a chain would leave nothing to show)
  AND NOT EXISTS (SELECT 1 FROM post_archive t WHERE t.post_id=v.uncensored_post_id)
ON CONFLICT (post_id) DO NOTHING
"""


def cmd_accept(args):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT accepted_by FROM censor_twin_batch WHERE batch=%s FOR UPDATE", (args.batch,))
        row = cur.fetchone()
        if row is None:
            raise SystemExit(f"no batch {args.batch}")
        if row[0]:
            raise SystemExit(f"batch {args.batch} was already accepted by {row[0]}")
        cur.execute(ACCEPT, {"batch": args.batch, "by": args.by})
        archived = cur.rowcount
        cur.execute("UPDATE censor_twin_batch SET accepted_by=%s, accepted_at=now() WHERE batch=%s",
                    (args.by, args.batch))
        conn.commit()
    print(f"batch {args.batch}: {archived} posts archived (accepted by {args.by})")


def cmd_status(args):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT b.batch, b.scope, b.candidates, b.verified, b.rejected, b.verifier,
                              b.accepted_by, (SELECT count(*) FROM post_archive a WHERE a.batch=b.batch)
                       FROM censor_twin_batch b ORDER BY b.created_at""")
        for row in cur.fetchall():
            print("\t".join("" if v is None else str(v) for v in row))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("candidates")
    c.add_argument("--artist", required=True, help="artist tag name, e.g. haniodon")
    # Haniodon 2026-11-29, by eye: 0-1 the same drawing; 5 and 7 situation variants (pose,
    # expression); 8+ other drawings. A band match alone is chance (best distance ~15-22).
    c.add_argument("--max-distance", type=int, default=4,
                   help="dHash Hamming distance (default 4)")
    c.add_argument("--limit", type=int)
    c.add_argument("--out", required=True)
    k = sub.add_parser("calibration")
    k.add_argument("--out", required=True)
    k.add_argument("--seed", type=int, default=1129)
    i = sub.add_parser("import")
    i.add_argument("--batch", required=True)
    i.add_argument("--candidates", required=True)
    i.add_argument("--verdicts", required=True)
    i.add_argument("--verifier", required=True, help="who ran the VLM and which model")
    i.add_argument("--sheet", help="PNG of 20 random verified pairs for kuralead")
    f = sub.add_parser("import-findings")
    f.add_argument("--batch", required=True)
    f.add_argument("--findings", required=True)
    f.add_argument("--scope", required=True, help="e.g. artist:haniodon")
    f.add_argument("--verifier", help="default: the file's 'made'")
    f.add_argument("--sheet")
    a = sub.add_parser("accept")
    a.add_argument("--batch", required=True)
    a.add_argument("--by", required=True)
    sub.add_parser("status")
    args = ap.parse_args(argv)
    {"candidates": cmd_candidates, "calibration": cmd_calibration, "import": cmd_import, "import-findings": cmd_import_findings,
     "accept": cmd_accept, "status": cmd_status}[args.cmd](args)


if __name__ == "__main__":
    main()
