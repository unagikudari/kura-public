"""A collection without a source (`manual:pool/<id>`) is not a work: its memberships must not join the works it
borrows from into one group (2026-11-28: [検証]/[LoRA候補]/mined lists chained 917 of fellatio's 932 labels into one
component, so no whole-group holdout existed and every candidate was held)."""
import subprocess, sys
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import pytest
sys.path.insert(0, str(Path(__file__).parent))
from full_schema import cluster, load
from tagger import dedicated_protocol as d


@pytest.fixture(scope="module")
def pg():
    with cluster() as c:
        yield c


def psql(url, sql):
    v = urlsplit(url); q = parse_qs(v.query)
    out = subprocess.run(["/usr/lib/postgresql/18/bin/psql", "-h", q["host"][0], "-p", q["port"][0], "-U", "postgres",
                          "-d", v.path.lstrip("/"), "-XAtq", "-F", ",", "-v", "ON_ERROR_STOP=1", "-c", sql],
                         check=True, capture_output=True, text=True).stdout
    return [tuple(int(x) for x in line.split(",")) for line in out.splitlines() if line]


def test_a_collection_does_not_join_the_works_it_borrows_from(pg):
    url = load(*pg)
    psql(url, """
      INSERT INTO post(id,creation_time,safety,type,checksum,"mime-type",version,status,data,media_location)
      SELECT i, now(), 'safe', 'image', 'c'||i, 'image/png', 1, 'ok', decode('01','hex'), 'pg' FROM generate_series(1,5) i;
      INSERT INTO pool(id,category_id,version,creation_time)
      SELECT i, (SELECT id FROM pool_category ORDER BY id LIMIT 1), 1, now() FROM (VALUES (10),(11),(12)) v(i);
      INSERT INTO pool_url(pool_id,url,is_primary) VALUES
        (10,'https://example.test/users/1',true), (11,'https://example.test/users/2',true), (12,'manual:pool/12',true);
      INSERT INTO pool_post(pool_id,post_id,ord) VALUES (10,1,0),(10,2,1),(11,3,0),(11,4,1),(12,2,0),(12,3,1);
    """)
    edges = [list(e) for e in psql(url, d.grouping_edges_sql())]
    groups = d.connected_groups([1, 2, 3, 4, 5], edges)
    assert groups[1] == groups[2] and groups[3] == groups[4]       # each source pool is one work
    assert groups[2] != groups[3]                                    # the collection does not bridge them
    assert len({groups[i] for i in (1, 3, 5)}) == 3


def test_a_creator_pool_does_not_join_its_works_but_a_work_stays_one_group(pg):
    # kuralead 2026-12-02 (option A): Hiretsu_AI's creator pool joined 16 works, 179 of dildo_riding's 198 negatives
    url = load(*pg)
    psql(url, """
      INSERT INTO post(id,creation_time,safety,type,checksum,"mime-type",version,status,data,media_location)
      SELECT i, now(), 'safe', 'image', 'w'||i, 'image/png', 1, 'ok', decode('01','hex'), 'pg' FROM generate_series(1,7) i;
      INSERT INTO pool(id,category_id,version,creation_time)
      SELECT i, (SELECT id FROM pool_category ORDER BY id LIMIT 1), 1, now() FROM (VALUES (20),(21),(22)) v(i);
      INSERT INTO pool_url(pool_id,url,is_primary) VALUES
        (20,'https://example.test/users/9',true), (21,'https://example.test/artworks/1',true),
        (22,'https://example.test/artworks/2',true);
      INSERT INTO pool_post(pool_id,post_id,ord) VALUES (20,1,0),(20,2,1),(20,3,2),(20,4,3),(21,1,0),(21,2,1),(22,3,0),(22,4,1);
      UPDATE post SET duplicate_of=4 WHERE id=5;
    """)
    creator = [list(e) for e in psql(url, d.grouping_edges_sql())]
    by_creator = d.connected_groups([1, 2, 3, 4, 5, 6], creator)
    assert by_creator[1] == by_creator[3]                               # v3: the creator's pool joined the works
    works = [list(e) for e in psql(url, d.grouping_edges_sql("", [20]))]
    groups = d.connected_groups([1, 2, 3, 4, 5, 6, 7], works)
    assert groups[1] == groups[2] and groups[3] == groups[4] == groups[5]   # a work, and its duplicate, stay one
    assert groups[1] != groups[3] and groups[6] not in (groups[1], groups[3])
    # a holdout never holds part of a work
    labels = {1: 1, 2: 1, 3: 0, 4: 0, 5: 0, 6: 0, 7: 1}
    split = d.fixed_split(labels, groups, positive=1, negative=1, seed=7, tolerance=0.1)
    for part in ("train", "heldout"):
        other = "heldout" if part == "train" else "train"
        assert not {groups[i] for i in split[part]} & {groups[i] for i in split[other]}


def test_the_measurement_shows_how_much_of_the_holdout_one_author_is():
    authors = {"1": "pool:792", "2": "pool:792", "3": "pool:792", "4": "chisato"}
    got = d.by_author({1: .9, 2: .9, 3: .1, 4: .9, 5: .2}, {1: 1, 2: 0, 3: 0, 4: 1, 5: 0}, .5, authors)
    assert got["largest_share"] == 3 / 5 and got["authors"] == 3
    top = got["top"][0]
    assert top["author"] == "pool:792" and (top["n"], top["tp"], top["fp"], top["precision"]) == (3, 1, 1, 0.5)
    assert {r["author"] for r in got["top"]} == {"pool:792", "chisato", "post:5"}


def test_a_whole_group_hold_under_an_older_grouping_is_measured_again(tmp_path, monkeypatch):
    import json
    from api.tagger_core.learning_artifacts import job_root
    from tagger.reconciler import regrouped
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    held = {"rejected_reason": "hold: disposition=hold reason=whole_group_split_unavailable gt(pos=1, neg=2)",
            "lifecycle_event_id": 5}
    root = job_root("t", 5); root.mkdir(parents=True)
    (root / "snapshot.json").write_text(json.dumps({"graph_edges": [[1, 2]] * 50, "grouping_policy": "old/v3"}))
    assert regrouped("t", held)
    (root / "snapshot.json").write_text(json.dumps({"grouping_policy": d.POLICY}))
    assert not regrouped("t", held)
    assert not regrouped("t", dict(held, rejected_reason="serving_quality_failed:precision"))
    assert not regrouped("absent", dict(held, lifecycle_event_id=6))
