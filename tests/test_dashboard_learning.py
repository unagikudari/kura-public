from datetime import datetime, timezone

from api.services.dashboard_review_catalog import project
from api.tagger_core.dashboard_actions import label_fixable, learning_reason, learning_rows


def reg(tag, reason=None, status="rejected", support=None, attempts=1):
    return dict(tag=tag, status=status, rejected_reason=reason, support=support, attempts=attempts,
                requested_at="2026-11-28T00:00:00+00:00")


def test_reasons_are_plain_and_name_the_missing_side():
    split = "hold: disposition=hold reason=insufficient_human_split_support gt(pos=46, neg=1) — x"
    support = {"positive": {"observed": 46, "required": 40}, "negative": {"observed": 1, "required": 70}}
    assert learning_reason(reg("a", split, support=support)) == "人の確認が足りない（違う例 1/70）"
    assert learning_reason(reg("a", "hold: reason=whole_group_split_unavailable")) == "似た画像を学習用と評価用に分けられない"
    assert learning_reason(reg("a", "serving_quality_failed:prediction_support,precision")) == \
        "不合格: 評価画像の正例が少ない・誤検出が多い"
    assert learning_reason(reg("a", status="pending")) == "判定待ち"
    assert label_fixable(reg("a", split)) and label_fixable(reg("a", "serving_quality_failed:recall"))
    # kuralead 2026-11-29: a tag whose images cannot be split into whole groups is unblocked by judging the
    # groups the learning job listed (review-groups.json) — answering is what moves it.
    assert label_fixable(reg("a", "hold: reason=whole_group_split_unavailable"))
    assert not label_fixable(reg("a", split, status="validated"))


def test_rows_give_one_state_and_one_action_unblockable_first():
    sets = [dict(tag="b", purpose="historical_label_recheck", lane="lora_findings", queue_sha256="f" * 64,
                 schema_version=2, remaining=40),
            dict(tag="b", purpose="training_support", lane="lifecycle", queue_sha256="e" * 64,
                 schema_version=2, remaining=90)]
    rows = learning_rows(
        [reg("a", "hold: reason=whole_group_split_unavailable", attempts=9),
         reg("b", "hold: reason=insufficient_human_split_support", attempts=1),
         reg("c", "stale_training_labels"),
         reg("run", "serving_quality_failed:precision")],
        [dict(tag="run", since="2026-11-28T00:00:00+00:00", state="running", retry_after=None)],
        [dict(tag="queued", at=None)],
        [dict(tag="ok", version=3, updated_at=None)],
        sets)
    assert [(r["tag"], r["state"]) for r in rows] == [
        ("run", "running"), ("queued", "running"), ("ok", "passed"),
        ("b", "stopped"), ("a", "stopped"), ("c", "stopped")]
    b = rows[3]["action"]
    assert b == dict(label="90 枚に答える", href="/tagger-review/" + "e" * 64)
    assert rows[4]["action"] == dict(label="kuralead が対応中")
    assert rows[5]["action"] == dict(label="次の学習で自動再試行")


def test_blocked_tags_sets_go_first_and_base_comparison_after():
    def row(key, purpose, kind, schema=2, cohort=None):
        return dict(queue_sha256=key * 64, tag=key, purpose=purpose, schema_version=schema, review_kind=kind,
                    lane="lifecycle", cohort_kind=cohort, total=20, answered=5,
                    created_at=datetime(2026, 11, 27, tzinfo=timezone.utc))
    source = [row("a", "base_comparison", "blind_comparison", 3, "base_switch"),
              row("b", "historical_label_recheck", "recheck"),
              row("c", "training_support", "training_support")]
    pending, _ = project(source, blocked={"b"})
    assert [p["tag"] for p in pending] == ["b", "a", "c"]
    assert pending[0]["label"] == "学習を止めている"
    assert pending[0]["remaining"] == 15
