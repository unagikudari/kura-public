"""szurubooru's empty tables stay out of kura's code (kura#41; owner 2026-12-04 「szurubooru は捨てていい」).

`comment` / `comment_score` / `post_score` / `post_feature` / `post_note` / `tag_suggestion` came from szurubooru,
were measured at 0 rows (2026-09-03, again 2026-12-04) and have no writer. Their ORM models, the Post / Tag
relationships and the post JSON fields built from them (commentCount, noteCount, featureCount, score, …) are removed;
the tables themselves are dropped by the owner's upgrade (docs/notes/szurubooru-retirement-inventory.md). Until then
nothing may start writing them. No database here: the code paths are what is fixed.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
API = REPO / "api"
DEAD_TABLES = ("comment", "comment_score", "post_score", "post_feature", "post_note", "tag_suggestion")
DEAD_MODELS = ("Comment", "CommentScore", "PostScore", "PostFeature", "PostNote", "TagSuggestion")
DEAD_FIELDS = ("commentCount", "noteCount", "featureCount", "ownScore", "relationCount", "lastFeatureTime",
               "favoritedBy", "hasCustomThumbnail")


def _sources():
    for root in (API, REPO / "scripts"):
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(REPO).as_posix()
            if "/alembic/" in rel or rel.startswith("api/alembic"):
                continue
            yield rel, path.read_text()


def test_the_dead_models_and_relationships_are_gone():
    models = (API / "db" / "models.py").read_text()
    assert not [m for m in DEAD_MODELS if re.search(rf"\bclass {m}\(", models)]
    assert not [t for t in DEAD_TABLES if f'__tablename__ = "{t}"' in models]
    for rel in ("scores", "features", "notes", "comments", "suggestions"):
        assert f"    {rel} = relationship(" not in models, rel


def test_the_post_json_has_no_szurubooru_fields():
    schema = (API / "schemas" / "post.py").read_text()
    assert not [f for f in DEAD_FIELDS if re.search(rf"\b{f}\s*:", schema)]
    assert not re.search(r"^\s+score\s*:", schema, re.M)
    info = (API / "routers" / "info.py").read_text()
    assert not [k for k in ("userNameRegex", "featuredPost", "featuringUser", "diskUsage", "canSendMails") if k in info]


def test_nothing_writes_the_dead_tables():
    pat = re.compile(r"\b(?:INSERT\s+INTO|UPDATE)\s+(?:public\.)?\"?(" + "|".join(DEAD_TABLES) + r")\"?\b", re.I)
    bad = [(rel, m.group(1)) for rel, src in _sources() for m in pat.finditer(src)]
    assert not bad, f"a writer for a table that is about to be dropped: {bad}"


def test_the_dead_comments_router_stays_deleted():
    assert not (API / "routers" / "comments.py").exists()
    assert "comments" not in (API / "main.py").read_text()


def test_the_columns_0230_drops_are_not_mapped():
    """Unmapped before the owner's 0230 drops them: between primary's DROP COLUMN and the reload, old workers must not
    SELECT a column that is gone (every user / token read goes through these models)."""
    models = (API / "db" / "models.py").read_text()
    for col in ("password_hash", "password_salt", "last_usage_time"):
        assert not re.search(rf'sa\.Column\(\s*"{col}"', models), col
