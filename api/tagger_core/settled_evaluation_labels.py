"""Answers given on a decided candidate's production check teach the next candidate.

A production check (/3 candidate_evaluation set) measures one registered model and its answers never pin while that
model is undecided (evaluation independence). Once the registration is decided (validated or rejected), the owner's
answers are ordinary human judgments about catalog images — exactly the hard cases the next model needs (2026-11-29:
no_humans and goblin each scored 4-8 % precision on 375 owner answers; those images never reached training).
They are applied like a recheck answer (post_tag, audit, human pin → human_correction GT). The next candidate's
production frame samples outside its training groups, so its own check stays independent.
A newer human pin on the same post and tag always wins; an existing pin with the same state is left alone.
"""
from sqlalchemy import text

from .post_exclusion import not_excluded

ADOPTABLE = f"""
SELECT DISTINCT ON (m.post_id, q.tag_id)
       m.post_id, q.tag_id, n.name AS tag, a.decision, a.id AS event_id, a.actor_name, a.received_at
FROM tagger_review_set q
JOIN tagger_registration_request r ON r.artifact_sha256 = q.model_sha256 AND r.status <> 'pending'
JOIN tag_name n ON n.tag_id = q.tag_id AND n.ord = 0
JOIN tagger_review_set_member m ON m.queue_sha256 = q.queue_sha256
JOIN LATERAL (
    SELECT id, decision, actor_name, received_at FROM tagger_human_review_event
    WHERE queue_sha256 = m.queue_sha256 AND post_id = m.post_id ORDER BY id DESC LIMIT 1
) a ON a.decision IN ('present', 'absent')
WHERE q.purpose = 'candidate_evaluation' AND {not_excluded('m.post_id')}
  AND NOT EXISTS (
      SELECT 1 FROM post_tag_pin pin WHERE pin.post_id = m.post_id AND pin.tag_id = q.tag_id
        AND (pin.state = a.decision OR pin.pinned_at > a.received_at))
ORDER BY m.post_id, q.tag_id, a.id DESC
"""


async def adopt_settled_evaluation_answers(db, *, limit=2000) -> dict:
    from api.services.human_review import apply_human_decision

    rows = (await db.execute(text(ADOPTABLE + " LIMIT :limit"), {"limit": limit})).mappings().all()
    adopted = 0
    for row in rows:
        present = (await db.execute(text("SELECT EXISTS(SELECT 1 FROM post_tag WHERE post_id=:p AND tag_id=:t)"),
                                    {"p": row["post_id"], "t": row["tag_id"]})).scalar_one()
        await apply_human_decision(db, dict(post_id=row["post_id"], tag_id=row["tag_id"], tag=row["tag"],
                                            tag_present=present),
                                   row["decision"], f"{row['actor_name']} (production check, adopted)")
        adopted += 1
    return {"adopted": adopted}
