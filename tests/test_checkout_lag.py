"""A node whose checkout lags origin/main shows on the fleet health panel (2026-11-29: nodec
ran three versions behind and nobody knew)."""
import importlib.util
import json
import subprocess
from pathlib import Path

from api.services import lifecycle_health as lh

SPEC = importlib.util.spec_from_file_location("checkout_lag", Path(__file__).resolve().parents[1] / "scripts/checkout_lag.py")
cl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cl)
T, OLD, NEW = "t" * 40, "a" * 40, "b" * 40


def row(head, *, lacking=(), known=True, now=10_000):
    return cl.measure("nodec", head, T, now=now, max_lag_s=3600,
                      known=lambda sha: known, missing=lambda h: list(lacking))


def test_a_node_is_behind_once_it_has_lacked_a_main_commit_for_longer_than_the_max():
    assert row(T)["state"] == "current"
    assert row(OLD, lacking=[(NEW, 10_000 - 600)])["state"] == "catching_up"
    behind = row(OLD, lacking=[(NEW, 10_000 - 3 * 3600), (T, 10_000 - 60)])
    assert (behind["state"], behind["behind_commits"], behind["lag_s"]) == ("behind", 2, 3 * 3600)


def test_a_node_that_cannot_be_measured_is_never_reported_current():
    assert row(None)["state"] == "unreachable"
    assert row(OLD, known=False)["state"] == "unknown_commit"
    assert row(OLD, lacking=[])["state"] == "ahead"


def write(tmp_path, nodes, observed_at):
    p = tmp_path / "lag.json"
    p.write_text(json.dumps({"schema": "kura-checkout-lag/1", "observed_at": observed_at,
                             "max_lag_s": 3600, "nodes": nodes}))
    return p


def test_the_panel_names_the_lagging_nodes(tmp_path):
    p = write(tmp_path, [{"host": "primary", "state": "current"},
                         {"host": "nodec", "state": "behind", "lag_s": 7200, "behind_commits": 3}], 1000)
    out = lh.checkout_lag(p, now=lambda: 1100)
    assert out["state"] == "lagging" and out["problems"] == ["nodec"]
    assert lh.checkout_lag(write(tmp_path, [{"host": "primary", "state": "current"}], 1000),
                           now=lambda: 1100)["state"] == "current"


def test_a_missing_or_old_measurement_is_reported_not_silent(tmp_path):
    assert lh.checkout_lag(tmp_path / "absent.json")["state"] == "unmeasured"
    p = write(tmp_path, [{"host": "primary", "state": "current"}], 1000)
    assert lh.checkout_lag(p, now=lambda: 1000 + lh.CHECKOUT_LAG_STALE_S + 1)["state"] == "stale"


def test_the_rendered_panel_shows_a_lagging_node():
    report = {"last_publication": {"at": None, "last_30d": 0}, "published_heads": [],
              "pending": {"candidates": [], "hidden": 0}, "recent_stops": [],
              "checkout_lag": {"state": "lagging", "problems": ["nodec"], "nodes": [
                  {"host": "nodec", "state": "behind", "behind_commits": 3, "lag_s": 7200, "head": OLD}]}}
    html = lh.render(report, lambda v: str(v))
    assert "checkout が遅れているノード: nodec" in html and "<td>120" in html


def test_push_delivery_places_the_bundle_then_the_declaration(tmp_path, monkeypatch):
    """p52 (2026-11-29): primary gives a node that cannot fetch what it lacks; the declaration is
    written last, after the bundle is in place, and names origin/main."""
    decl = tmp_path / "decl.json"; decl.write_text('{"nodes": {"p52": {}}}')
    monkeypatch.setattr(cl, "declaration_path", lambda: decl)
    calls = []

    def run(args, **kw):
        calls.append((args, kw.get("input")))
        if args[:3] == ["git", "-C", str(cl.REPO)]:
            Path(args[5]).write_bytes(b"bundle")
        return subprocess.CompletedProcess(args, 0, b"", b"")
    out = cl.deliver("p52", "/home/tester", "a" * 40, "b" * 40, known=lambda sha: True,
                      workdir=tmp_path, run=run)
    assert out == {"delivered": "b" * 40, "declaration": True}
    assert calls[0][0][4:] == ["create", str(tmp_path / "p52.bundle"), "refs/remotes/origin/main", "--not", "a" * 40]
    assert calls[2][0][-1] == "p52:/home/tester/.local/state/kura/canonical-push/origin-main.bundle.partial"
    final, declaration = calls[3]
    assert "mv /home/tester/.local/state/kura/canonical-push/origin-main.bundle.partial" in final[-1]
    assert json.loads(declaration)["commit"] == "b" * 40
    assert not (tmp_path / "p52.bundle").exists()
    node_decl, data = calls[4]                     # #192: the node declaration goes with it (no ops key on the node)
    assert "canonical-push/nodes.json" in node_decl[-1] and data == decl.read_bytes()


def test_push_delivery_sends_everything_when_the_node_head_is_unknown(tmp_path):
    calls = []

    def run(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, b"", b"")
    cl.deliver("p52", "/h", "c" * 40, "b" * 40, known=lambda sha: False, workdir=tmp_path, run=run)
    assert calls[0][4:] == ["create", str(tmp_path / "p52.bundle"), "refs/remotes/origin/main"]


def test_a_failed_delivery_is_reported_not_raised(tmp_path):
    def run(args, **kw):
        raise subprocess.CalledProcessError(255, args)
    assert cl.deliver("p52", "/h", None, "b" * 40, known=lambda s: True, workdir=tmp_path, run=run) == {
        "delivered": None, "error": "CalledProcessError"}


def test_a_current_push_node_gets_the_declaration(tmp_path, monkeypatch):
    monkeypatch.setattr(cl, "declaration_path", lambda: tmp_path / "absent.json")   # none here: said, not raised
    sent = []

    def run(args, **kw):
        sent.append((args, kw.get("input")))
        return subprocess.CompletedProcess(args, 0, b"", b"")
    assert cl.declare("nodec", "/home/tester", "b" * 40, run=run) == {"declared": "b" * 40, "declaration": False}
    assert json.loads(sent[0][1])["commit"] == "b" * 40 and "origin-main.json" in sent[0][0][-1]


def test_a_current_checkout_serving_an_old_api_is_a_problem():
    row = {"host": "trainer", "state": "current", "head": "e9e67c12" + "0" * 32}
    out = cl.serving(dict(row), ["5c6f0afe"])
    assert out["state"] == "serving_stale" and out["checkout_state"] == "current"
    assert cl.serving(dict(row), ["e9e67c12"])["state"] == "current"
    assert cl.serving(dict(row), [])["state"] == "current"          # no API on this node
    assert cl.serving(dict(row), None)["state"] == "current"        # not measured


def test_health_names_a_stale_api():
    from api.services import lifecycle_health as lh
    assert "serving_stale" in lh.LAG_PROBLEMS
