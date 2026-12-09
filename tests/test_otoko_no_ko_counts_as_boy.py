"""Owner ruling 2026-12-02: 男の娘 counts as a man (Danbooru). A crossdressing boy's post is not asked about the
people-count tags and its count labels do not teach (api/tagger_core/count_policy.py)."""
from api.tagger_core import count_policy as cp
from api.tagger_core import post_exclusion as pe
from api.tagger_core.review_censor_variants import review_candidate


def test_count_questions_skip_crossdressing_posts():
    sql = review_candidate("p.id", ":tag")
    assert cp.count_question_ok("p.id", ":tag") in sql
    assert "'1boy'" in sql and "'2boys'" in sql and "'1girl'" in sql and "'otoko_no_ko'" in sql


def test_count_labels_of_crossdressing_posts_do_not_teach():
    sql = pe.training_label("g")
    assert cp.count_label_teaches("g") in sql
    assert "cp.post_id=g.post_id" in sql
    assert "%" not in sql and ":" not in sql.replace("::", "")   # safe in psycopg2 and text()


def test_only_count_tags_are_affected():
    assert "otoko_no_ko" not in cp.COUNT_TAGS and "solo" not in cp.COUNT_TAGS
    assert set(cp.RULE_TAGS) <= set(cp.CROSSDRESS_TAGS)


def test_reference_photos_from_commons_are_never_review_images():
    # owner 2026-12-02: 「Commons から持ってきた豚の参考資料を人間に判定させないでくれ」
    sql = review_candidate("p.id", ":tag")
    assert "wikimedia|wikipedia" in sql and "rp.id=p.id" in sql
