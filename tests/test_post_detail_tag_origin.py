"""The post detail says where each tag came from (post_tag.origin, 0240 — owner 12-05 #173 (A)); lists leave it out."""
from types import SimpleNamespace

from api.routers import posts as P


def _tag(tid, name):
    return SimpleNamespace(tag_id=tid, names=[SimpleNamespace(name=name)], category=SimpleNamespace(name="general"),
                           post_count=1, localizations=[])


class _Loose(SimpleNamespace):
    def __getattr__(self, name):          # a field the serializer reads but this test does not care about
        return None


def _post():
    return _Loose(post_id=1, tags=[_tag(1, "1girl"), _tag(2, "smile")], user=None, favorited_by=[], _pools=[],
                           pools=[], safety="safe", type="image", checksum="x", file_size=1, creation_time=None,
                           last_edit_time=None, canvas_width=1, canvas_height=1, mime_type="image/png", flags=[],
                           source=None, notes=[], relations=[], version=1, tag_count=2, score=0, favorite_count=0,
                           comment_count=0, note_count=0, relation_count=0, feature_count=0, last_feature_time=None)


def test_the_detail_carries_origin_and_lists_do_not():
    out = P._serialize_post(_post(), None, {}, None, {}, tag_origins={1: ("tagger", "page"), 2: ("human", None)})
    by = {t.names[0]: (t.origin, t.originUnit) for t in out.tags}
    assert by == {"1girl": ("tagger", "page"), "smile": ("human", None)}
    listed = P._serialize_post(_post(), None, {}, None, {})
    assert {t.origin for t in listed.tags} == {None}


def test_microtag_has_the_optional_fields():
    from api.schemas.common import MicroTag
    t = MicroTag(names=["a"], category="general")
    assert t.origin is None and t.originUnit is None
