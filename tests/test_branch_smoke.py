"""scripts/devtools/branch_smoke.py (#84): the shape comparison names what only one side has and a changed type, and
leaves a null on one side alone; the env file reader takes systemd's KEY=VALUE lines."""
import importlib.util
from pathlib import Path

_s = importlib.util.spec_from_file_location("branch_smoke", Path(__file__).resolve().parents[1] / "scripts/devtools/branch_smoke.py")
S = importlib.util.module_from_spec(_s); _s.loader.exec_module(S)


def test_shape_difference():
    main = {"total": 3, "results": [{"id": 1, "posts": [1, 2], "name": "a", "cover": None}]}
    branch = {"total": 3, "results": [{"id": 1, "posts": [{"id": 1}], "name": None, "extra": True}]}
    diff = S.shape_diff(S.shape(main), S.shape(branch))
    assert "$.results[0].cover: only on main" in diff and "$.results[0].extra: only on the branch" in diff
    assert any(d.startswith("$.results[0].posts[0]:") for d in diff)            # ids became objects
    assert not any(".name" in d for d in diff)                                  # a null is not a shape change
    assert S.shape_diff(S.shape(main), S.shape(main)) == []


def test_env_file(tmp_path):
    f = tmp_path / "env"
    f.write_text('# c\nA=1\nexport B="two words"\n\nC=x=y\n')
    assert S.read_env_file(f) == {"A": "1", "B": "two words", "C": "x=y"}
