"""#308: main's red tests become one task per file for the declared owner, updated in place, closed when green."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import main_red_tasks as m  # noqa: E402

LANES = {"lane-lead": "the-lead", "lane-web": "web-agent"}


class Table:
    def __init__(self, owners):
        self.owners, self.tasks, self.calls = owners, [], []

    def __call__(self, method, path, body):
        self.calls.append((method, path))
        if path == "/api/tasks/signal-owners":
            return {"owners": [{"prefix": p, "owner_lane": l} for p, l in self.owners.items()]}
        if method == "GET":
            return {"tasks": [dict(t) for t in self.tasks]}
        if method == "POST":
            t = {"id": len(self.tasks) + 1, **body}
            self.tasks.append(t)
            return t
        t = next(t for t in self.tasks if f"/api/tasks/{t['id']}" == path)
        t.update(body)
        return t


def kept(tmp_path, sha, failed=(), flaky=()):
    (tmp_path / f"{sha}.json").write_text(json.dumps({"failed": list(failed), "flaky": list(flaky), "passed": 9}))


def test_one_task_per_file_for_the_declared_owner_and_undeclared_to_the_catch_all(tmp_path):
    table = Table({"": "lane-lead", "test:test_post_work": "lane-web"})
    kept(tmp_path, "a" * 40, failed=["tests/test_post_work_db.py::test_one", "tests/test_post_work_db.py::test_two[x y]",
                                     "tests/test_grab.py::test_g"], flaky=["tests/test_fresh_install.py::test_f"])
    m.run(tmp_path, "a" * 40, table, LANES)
    by = {t["title"]: t for t in table.tasks}
    assert set(by) == {"main で赤: tests/test_post_work_db.py", "main で赤: tests/test_grab.py",
                       "並列だけで赤: tests/test_fresh_install.py"}
    assert by["main で赤: tests/test_post_work_db.py"]["owner"] == "web-agent"     # the longest test: prefix
    assert "2 件" in by["main で赤: tests/test_post_work_db.py"]["note"]
    assert by["main で赤: tests/test_grab.py"]["owner"] == "the-lead"                 # undeclared: the catch-all's owner
    assert by["main で赤: tests/test_grab.py"]["note"].startswith("持ち主未宣言")
    assert all(t["requested_by"] == "merge-local" and t["kind"] == "fix" for t in table.tasks)


def test_the_same_red_on_a_later_main_adds_nothing_and_green_closes(tmp_path):
    table = Table({"": "lane-lead"})
    kept(tmp_path, "a" * 40, failed=["tests/test_grab.py::test_g", "tests/test_x.py::test_x"])
    m.run(tmp_path, "a" * 40, table, LANES)
    kept(tmp_path, "b" * 40, failed=["tests/test_grab.py::test_g"])
    did = m.run(tmp_path, "b" * 40, table, LANES)
    assert len(table.tasks) == 2 and [d for d in did if "added" in d or "updated" in d] == []
    x = next(t for t in table.tasks if t["title"].endswith("test_x.py"))
    assert x["state"] == "done" and "bbbbbbbb" in x["note"]


def test_a_new_declaration_moves_the_task_and_no_result_changes_nothing(tmp_path):
    table = Table({"": "lane-lead"})
    kept(tmp_path, "a" * 40, failed=["tests/test_grab.py::test_g"])
    m.run(tmp_path, "a" * 40, table, LANES)
    table.owners["test:test_grab"] = "lane-web"
    m.run(tmp_path, "a" * 40, table, LANES)
    assert table.tasks[0]["owner"] == "web-agent" and not table.tasks[0]["note"].startswith("持ち主未宣言")
    n = len(table.calls)
    assert m.run(tmp_path, "c" * 40, table, LANES) == [] and len(table.calls) == n


def test_a_parallel_only_red_closes_after_two_greens_and_reopens_its_own_task(tmp_path):
    table = Table({"": "lane-lead"})
    kept(tmp_path, "a" * 40, flaky=["tests/test_f.py::test_f"])
    m.run(tmp_path, "a" * 40, table, LANES)
    kept(tmp_path, "b" * 40)
    m.run(tmp_path, "b" * 40, table, LANES)
    assert table.tasks[0]["state"] == "requested" and "緑 1 回" in table.tasks[0]["note"]
    kept(tmp_path, "c" * 40, flaky=["tests/test_f.py::test_f"])            # red again: the marker goes
    m.run(tmp_path, "c" * 40, table, LANES)
    assert "緑 1 回" not in table.tasks[0]["note"]
    for sha in ("d", "e"):
        kept(tmp_path, sha * 40)
        m.run(tmp_path, sha * 40, table, LANES)
    assert table.tasks[0]["state"] == "done"
    kept(tmp_path, "f" * 40, flaky=["tests/test_f.py::test_f"])
    did = m.run(tmp_path, "f" * 40, table, LANES)
    assert len(table.tasks) == 1 and table.tasks[0]["state"] == "requested" and "reopened" in did[0]


def test_a_main_red_closes_at_once_and_reopens_the_same_number(tmp_path):
    table = Table({"": "lane-lead"})
    kept(tmp_path, "a" * 40, failed=["tests/test_g.py::test_g"])
    m.run(tmp_path, "a" * 40, table, LANES)
    kept(tmp_path, "b" * 40)
    m.run(tmp_path, "b" * 40, table, LANES)
    assert table.tasks[0]["state"] == "done"
    kept(tmp_path, "c" * 40, failed=["tests/test_g.py::test_g"])
    m.run(tmp_path, "c" * 40, table, LANES)
    assert len(table.tasks) == 1 and table.tasks[0]["state"] == "requested"


def test_a_declaration_naming_the_agent_counts_and_an_undeclared_file_keeps_a_hand_set_owner(tmp_path):
    table = Table({"": "lane-lead", "test:test_named": "web-agent"})
    kept(tmp_path, "a" * 40, failed=["tests/test_named.py::test_n", "tests/test_free.py::test_f"])
    m.run(tmp_path, "a" * 40, table, LANES)
    by = {t["title"]: t for t in table.tasks}
    assert by["main で赤: tests/test_named.py"]["owner"] == "web-agent"
    assert not by["main で赤: tests/test_named.py"]["note"].startswith("持ち主未宣言")
    by["main で赤: tests/test_free.py"]["owner"] = "someone-by-hand"
    kept(tmp_path, "b" * 40, failed=["tests/test_named.py::test_n", "tests/test_free.py::test_f2"])
    m.run(tmp_path, "b" * 40, table, LANES)
    assert by["main で赤: tests/test_free.py"]["owner"] == "someone-by-hand"


def test_a_parallel_only_task_green_once_still_follows_a_new_declaration(tmp_path):
    table = Table({"": "lane-lead"})
    kept(tmp_path, "a" * 40, flaky=["tests/test_f.py::test_f"])
    m.run(tmp_path, "a" * 40, table, LANES)
    assert table.tasks[0]["owner"] == "the-lead"
    table.owners["test:test_f"] = "web-agent"
    kept(tmp_path, "b" * 40)
    m.run(tmp_path, "b" * 40, table, LANES)
    assert table.tasks[0]["owner"] == "web-agent" and "緑 1 回" in table.tasks[0]["note"]
