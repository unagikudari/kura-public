"""Canonical evidence checks shared by read-only review and publication."""
from sqlalchemy import text
from .label_identity import label_identity, read_label_rows
from .learning_artifacts import digest
from .qualification_metrics import quality_floor
from .transitions import TransitionError, validate_registration_metrics_floor


def _cleanup_reason(metrics: dict | None) -> str:
    """`cleanup-capable` (掃除可) の理由を、owner が判断できる形で残す。

    これは **肯定的な判定** — 「絶対 floor には届かないが、正当な動作点で
    誤検出を差し引き N 件減らせる。自動配備はしないので owner 判断へ」。
    それが 2026-08-05 まで `no val breakdown provided` (検証内訳が無い) として
    却下されていた。smegma は **誤検出を 163,583 件減らせる**と判定されながら、
    記録上は「内訳を出さなかった」ことになっていた。

    状態機械 (0077) は pending/validated/rejected の 3 つしか持たない。pending に
    留めると review_pending が毎サイクル走査して単調増加するので終端は rejected に
    するが、**`cleanup-capable:` 前置で機械判別可能**にして、owner が「掃除可なのに
    埋もれている件」を一覧できるようにする。
    """
    c = (metrics or {}).get("classification") or {}
    bits = ["disposition=cleanup-capable"]
    if c.get("at"):
        bits.append(f"at={c['at']}")
    if c.get("lift") is not None:
        bits.append(f"lift={c['lift']:.2f}x")
    if c.get("net_fp_removed_deploy") is not None:
        bits.append(f"net={c['net_fp_removed_deploy']:,.0f}")
    if c.get("binding"):
        bits.append(f"binding={','.join(c['binding'])}")
    why = c.get("why") or "絶対 floor には届かないが配備母集団の誤検出を減らす"
    return f"cleanup-capable: {' '.join(bits)} — **owner 判断待ち** — {why}"


def _deployable_evidence_missing(metrics: dict | None) -> str | None:
    """`deployable` を validated にする前に、判定の根拠が実際に入っているかを見る。

    4 クラス判定器は `classification` を出し、旧 floor gate は `metrics["val"]` の
    tp/fp/fn を読む — **形が違うので旧 gate は新形式を必ず落とす**。だから
    deployable を旧 gate に通すのは二重チェックではなく壊れたチェックであり、
    素通しになる。かわりに **判定そのものの根拠**を確かめる。

    根拠が無ければ None を返さず理由を返す — 「判定器がそう言ったから」だけで
    validated にはしない (fail-closed)。
    """
    c = (metrics or {}).get("classification") or {}
    missing = [k for k in ("at", "lift", "verdict") if c.get(k) in (None, "")]
    if missing:
        return f"classification に {'/'.join(missing)} が無い"
    if c.get("verdict") != "deployable":
        return f"classification.verdict={c.get('verdict')!r} が disposition と一致しない"
    return None


def _hold_reason(metrics: dict | None, gt: dict | None) -> str:
    """**「測れなかった」を「基準未達」と書かない。**

    runner が disposition=hold を返すのは「判定に必要なものが揃っていないので
    判断を保留した」という意味で、**測った上で基準に届かなかったのとは別**。
    区別せずに floor gate へ流すと、gate は当然失敗し、その症状
    (`no val breakdown provided` = 検証内訳が無い) が理由として記録される。
    実際 2026-08-05 時点で **却下 55 件のうち 25 件がこのメッセージ**で、
    そのうち 7 件は metrics に `insufficient_gt_for_cv` と明記されていた。

    外から見ると「性能が足りないタグ」に見えるが、実際は「正例が 0〜1 件で
    CV が組めない」— **GT を足せば解けるものが、否決されたものとして見える**。
    monochrome は正例 1 / 負例 8,062、greyscale は正例 0 / 負例 687 だった。

    `hold:` 前置は機械判別のため — dashboard や query が「GT 待ち」と
    「基準未達」を分けられるようにする。
    """
    m = metrics or {}
    c = m.get("classification") or {}
    bits = ["disposition=hold"]
    if m.get("reason"):
        bits.append(f"reason={m['reason']}")
    g = gt or {}
    if g.get("positive") is not None or g.get("negative") is not None:
        bits.append(f"gt(pos={g.get('positive')}, neg={g.get('negative')})")
    if c.get("binding"):
        bits.append(f"binding={','.join(c['binding'])}")
    why = c.get("why") or "判定に必要なものが揃っていない"
    return f"hold: {' '.join(bits)} — {why}"


def _not_needed_reason(metrics: dict | None) -> str:
    """「不要」の理由を、あとから検証できる形にする。

    「不要」とだけ書くと、読んだ人は正しさを確かめられない。判定に使った
    動作点と差し引き件数を添える (どの点での話かで符号が変わるため:
    dark_anus は max_f1 で +577、P>=0.90 なら −6,630)。
    """
    c = (metrics or {}).get("classification") or {}
    bits = [f"disposition=not-needed"]
    if c.get("at"):
        bits.append(f"at={c['at']}")
    if c.get("lift") is not None:
        bits.append(f"lift={c['lift']:.2f}x")
    if c.get("net_fp_removed_deploy") is not None:
        bits.append(f"net={c['net_fp_removed_deploy']:,.0f}")
    why = c.get("why") or "配備母集団で見て head が要らない"
    return f"{' '.join(bits)} — {why}"


# ── 判定の手続きは 1 つ (review_pending と promote_validated が共有する) ──
#
# **なぜ 1 箇所にするか (2026-08-05 実測の障害)**
#
# 初版は review_pending だけを 4 クラス対応にし、promote_validated には
# `validate_registration_metrics_floor` (旧 gate) が残っていた。旧 gate は
# `metrics["val"]` の tp/fp/fn を読むが、新形式は `classification` を出すので
# **形が違う = 必ず落ちる**。結果:
#
#   - 配備可 18 件 (monochrome / greyscale / smegma / dark_labia_* …) が
#     status='validated' のまま **1 件も patch にならなかった**。
#     「学習したのにタガーが更新されない」の正体がこれ。
#   - さらに旧 gate の失敗を受けて validated 行を 'rejected' へ落とそうとし、
#     状態機械 (0077/0079) が終端行の書き換えを拒否して例外 →
#     **kura-tagger-auto-cycle.service が 15 分ごとに失敗**し、
#     以降の全タグの promotion も道連れになっていた。
#
# 判定手続きが 2 箇所にあると、片方だけが新形式を知っている状態が作れてしまう。
# 作れないようにする — 手続きはここ 1 つで、両方がこれを呼ぶ。


class Decision:
    """登録 1 件に対する判定。`ok` なら patch にしてよい。

    `bucket` は集計用の名前 (validated / not_needed / unmeasurable /
    owner_decision / rejected)。理由文には機械判別用の前置を付ける。
    """

    __slots__ = ("ok", "reason", "bucket")

    def __init__(self, ok: bool, reason: str = "", bucket: str = "validated"):
        self.ok, self.reason, self.bucket = ok, reason, bucket


# bucket (集計名) → tagger_registration_request.review_class (0154 の型付き列)。
# rejected_reason の前置 prose は rendering に降格 — 機械はこの列を読む (#55 P3)。
# decide() が新しい bucket を返すようになったら、この map と 0154 の CHECK を
# 同 commit で広げる (tests/test_registration_review_class.py が不一致で落ちる)。
BUCKET_TO_REVIEW_CLASS = {
    "validated": "deployable",
    "not_needed": "not_needed",
    "unmeasurable": "unmeasurable",
    "owner_decision": "owner_decision",
    "rejected": "floor_rejected",
}


def beats_incumbent(heldout: dict, incumbent: dict | None, config) -> bool:
    """owner 2026-11-28: a wrong tag is the problem. On the same held-out, the candidate puts no more wrong tags
    than the current tagger (fewer by `min_incumbent_fp_reduction` of them), keeps at least as many right ones, and
    is better on one of the two."""
    if not incumbent:
        return False
    try:
        need = float(config["min_incumbent_fp_reduction"])
        fp, tp, ifp, itp = (int(x) for x in (heldout["fp"], heldout["tp"], incumbent["fp"], incumbent["tp"]))
    except (KeyError, TypeError, ValueError):
        return False
    # never more wrong tags than now, never fewer right ones, and better on at least one (fellatio 1774: wrong
    # 11 → 7, right 4 → 24 — the current tagger mostly misses it); `need` asks for a share of the wrong tags removed
    return (0 <= need <= 1 and fp <= (1 - need) * ifp and tp >= itp and (fp < ifp or tp > itp))


def decide(metrics: dict | None, gt: dict | None, config, *, artifact_sha256=None, tag=None,
           incumbent: dict | None = None) -> Decision:
    """この登録を配備してよいか。**review/promotion で同じ答えを返す**。

    判定順は 4 クラスの意味そのもの:
      不要   — 測った上で「head は要らない」。配備すると純減する
      保留   — 測れなかった。GT を足せば解ける (基準未達と混ぜない)
      掃除可 — 自前 head が届かず、打ち手は既存モデルの閾値変更 → 人へ
      配備可 — 判定の根拠が実際に入っているかだけ確かめる (fail-closed)
      それ以外 (旧形式で classification が無い行) — 旧 floor gate にかける
    """
    if "serving_qualification" in (metrics or {}):
        # Negative measurements are terminal, not a request to approve a bad
        # model. Passing this gate still does not prove production precision.
        try:
            report = metrics["serving_qualification"]
            body = {k: v for k, v in report.items() if k != "sha256"}
            if (report["schema"] != "dedicated-serving-qualification/1"
                    or digest(body) != report["sha256"]
                    or not tag or report.get("tag") != tag
                    or not artifact_sha256 or report["bundle_sha256"] != artifact_sha256
                    or report["snapshot_sha256"] != metrics["snapshot_sha256"]
                    or report["threshold"] != metrics["threshold"]):
                raise ValueError("binding")
            if "deploy_precision" in ((report.get("quality_floor") or {}).get("reasons") or []):
                # No threshold reached min_precision at catalog prevalence (dedicated_protocol.deploy_threshold).
                return Decision(False, "serving_quality_failed:deploy_precision", "rejected")
            quality = quality_floor(report["heldout"], config)
            if report["parity"]["passed"] is not True:
                return Decision(False, "serving_parity_failed", "rejected")
            if not quality["passed"] and not (quality["reasons"] == ["precision"]
                                              and beats_incumbent(report["heldout"], incumbent, config)):
                return Decision(False, "serving_quality_failed:" + ",".join(quality["reasons"]), "rejected")
        except (ValueError, TypeError, KeyError, AttributeError):
            return Decision(False, "serving_evidence_invalid", "rejected")
        if metrics.get("production_review_insufficient_support"):
            return Decision(False, "production_evaluation_insufficient_support", "unmeasurable")
        return Decision(False, "awaiting_production_precision_and_fleet_qualification", "owner_decision")
    if (metrics or {}).get("requires_preprocessing_review") or (metrics or {}).get("feature_contract"):
        return Decision(False, "preprocessing contract requires independent calibration and fleet review", "owner_decision")
    disposition = (metrics or {}).get("disposition")
    if disposition == "not-needed":
        return Decision(False, _not_needed_reason(metrics), "not_needed")
    if disposition == "hold":
        return Decision(False, _hold_reason(metrics, gt), "unmeasurable")
    if disposition == "cleanup-capable":
        return Decision(False, _cleanup_reason(metrics), "owner_decision")
    if disposition == "deployable":
        # 旧 gate に通すのは二重チェックではなく**壊れたチェック**なので、
        # かわりに判定そのものの根拠を確かめる。
        gap = _deployable_evidence_missing(metrics)
        if gap:
            return Decision(False, f"deployable と申告されたが根拠が無い: {gap}",
                            "rejected")
        return Decision(True)
    try:
        validate_registration_metrics_floor(metrics, config)
    except TransitionError as e:
        return Decision(False, str(e), "rejected")
    return Decision(True)


async def incumbent_heldout(db, tag, post_ids):
    """The current tagger on the same held-out: a post counts as tagged by it when a machine (not a person) ever
    added the tag there. Labels are the human GT the held-out was drawn from."""
    rows = (await db.execute(text("""
        SELECT g.verdict='positive' AS truth,
               EXISTS (SELECT 1 FROM post_tag_audit a WHERE a.post_id=g.post_id AND a.actor_type<>'human'
                       AND :tag = ANY(a.added_tags)) AS tagged
        FROM tagger_gt_label g WHERE g.tag=:tag AND g.post_id = ANY(:ids)
    """), {"tag": tag, "ids": list(post_ids)})).all()
    return {"tp": sum(1 for r in rows if r.truth and r.tagged), "fp": sum(1 for r in rows if not r.truth and r.tagged)}


async def _evaluation_answered(db, registration_id) -> bool:
    if not (await db.execute(text("SELECT to_regclass('public.tagger_candidate_evaluation') IS NOT NULL "
                                  "AND to_regclass('public.tagger_review_member_answer') IS NOT NULL"))).scalar_one():
        return False
    return (await db.execute(text("""
        SELECT EXISTS (SELECT 1 FROM tagger_candidate_evaluation e
                       JOIN tagger_review_member_answer a ON a.queue_sha256 = e.queue_sha256
                       WHERE e.registration_id = :id)
    """), {"id": registration_id})).scalar_one()


async def review_current_registration(db, row, config):
    baseline = (row["gt"] or {}).get("label_sha256")
    # Once the owner's production check of this exact model exists, new labels do not void it (2026-11-28:
    # goblin — 500 answers thrown away because 12 recheck answers landed meanwhile). They start the next
    # training instead; a later registration supersedes this one. The labels are read only when they can matter
    # (reading every label of a large tag was 600 ms of the dashboard's review list, 2026-11-29).
    if baseline is not None and not (row["metrics"] or {}).get("production_review"):
        current = label_identity(await read_label_rows(db, row["tag"]))
        if baseline != current:
            return Decision(False, "stale_training_labels", "not_needed")
    incumbent = None
    report = (row["metrics"] or {}).get("serving_qualification")
    if isinstance(report, dict) and isinstance((report.get("scores") or {}).get("candidate"), dict):
        incumbent = await incumbent_heldout(db, row["tag"], [int(i) for i in report["scores"]["candidate"]])
    decision = decide(row["metrics"], row["gt"], config,
                      artifact_sha256=row["artifact_sha256"], tag=row["tag"], incumbent=incumbent)
    if (decision.reason == "awaiting_production_precision_and_fleet_qualification"
            and (row["metrics"] or {}).get("production_review")):
        from .canonical_evaluation import review_evidence_state
        from .production_estimate import REASON, below_floor, estimate_for

        if row.get("id") is not None and not await _evaluation_answered(db, row["id"]):
            # Before the owner answers anything: a candidate predicting the tag on far more catalog posts than carry
            # it cannot pass the owner's sample (2026-12-02, production_estimate). Once answers exist they decide.
            tag_id = (await db.execute(text("SELECT tag_id FROM tagger_registration_request WHERE id = :id"),
                                       {"id": row["id"]})).scalar_one()
            if below_floor(await estimate_for(db, tag_id, row["metrics"]), config):
                return Decision(False, REASON, "rejected")
        state = await review_evidence_state(db, row, config)
        if state == "production_evaluation_floor_not_met":
            # The owner's production check measured the model below the floor: terminal, so the registration settles
            # and its answers can teach the next candidate (settled_evaluation_labels, 2026-11-29).
            return Decision(False, state, "rejected")
        return Decision(False, state, "owner_decision")
    return decision
