"""#194 the owner's age check: only the owner's browser session answers (kuralead 2026-12-05 condition 1 — the database
function checks again, tests/test_age_db.py); workers only ask; an age_doubt names where it looked; a post already waiting
is not asked again. No database: the routes run against a fake session."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from api.errors import KuraError
from api.routers import age



class _Res:
    def __init__(self, rows=()): self.rows = list(rows)
    def first(self): return self.rows[0] if self.rows else None
    def __iter__(self): return iter(self.rows)
    def mappings(self): return self
    def all(self): return self.rows
    def scalar(self): return self.rows[0][0] if self.rows else None


class _Db:
    def __init__(self, posts=(10, 11, 12), waiting=(), not_child=()):
        self.posts, self.waiting, self.not_child, self.calls, self.committed = set(posts), set(waiting), set(not_child), [], False

    async def execute(self, stmt, params=None):
        sql, params = str(stmt), params or {}
        self.calls.append((sql, params))
        if sql.startswith("SELECT id FROM post WHERE id = ANY"):
            return _Res([(i,) for i in params["ids"] if i in self.posts])
        if "FROM age_state WHERE post_id = ANY" in sql and "pending" in sql:
            return _Res([(i, "pending") for i in params["ids"] if i in self.waiting]
                        + [(i, "not_child") for i in params["ids"] if i in self.not_child])
        if sql.startswith("SELECT 1 FROM kura_owner"):
            return _Res([(1,)] if params["u"] in OWNERS else [])
        if sql.startswith("SELECT 1 FROM post WHERE id ="):
            return _Res([(1,)] if params["id"] in self.posts else [])
        return _Res()

    async def commit(self): self.committed = True


def _request(user=None):
    return SimpleNamespace(state=SimpleNamespace(kura_authenticated_user=user), headers={})


OWNERS = {1, 2}       # kura_owner has two users (0235); today's answers come from user 2


def _session(monkeypatch, who):
    async def fake(request, db):
        return who
    monkeypatch.setattr(age, "_session_user", fake)


def _answer(monkeypatch, who, answer="not_child"):
    _session(monkeypatch, who)
    db = _Db()

    async def detail(db, post_id):
        return {"post_id": post_id}
    monkeypatch.setattr(age, "_detail", detail)
    out = asyncio.run(age.answer(age.Answer(post_id=10, answer=answer), _request(SimpleNamespace(user_id=7)), db))
    return out, db


@pytest.mark.parametrize("who", [None, (7, "kura-cc-web"), (5, "someone-else")],
                         ids=["agent token or machine key", "agent session", "another user's session"])
def test_only_the_owners_session_answers(monkeypatch, who):
    with pytest.raises(KuraError) as e:
        _answer(monkeypatch, who)
    assert e.value.status == 403


@pytest.mark.parametrize("uid", sorted(OWNERS))
def test_the_owner_answers_through_the_recording_function(monkeypatch, uid):
    out, db = _answer(monkeypatch, (uid, "owner"))
    sql, params = next(c for c in db.calls if "age_answer_record" in c[0])
    assert params["uid"] == uid and params["answer"] == "not_child" and "'session'" in sql
    assert db.committed and out == {"post_id": 10}


def test_the_answer_says_not_child_not_an_age():
    with pytest.raises(Exception):
        age.Answer(post_id=10, answer="adult")


def test_ask_skips_waiting_posts_and_names_unknown_ones(monkeypatch):
    _session(monkeypatch, None)
    db = _Db(waiting={11})
    out = asyncio.run(age.ask(age.Ask(post_ids=[10, 11, 99], reason="character_guess", evidence={"tags": ["x"]}),
                              _request(SimpleNamespace(user_id=7)), db))
    assert out == {"asked": [10], "already_waiting": [11], "unknown_posts": [99]}
    sql, params = next(c for c in db.calls if c[0].startswith("INSERT INTO age_question"))
    assert params["ids"] == [10] and params["uid"] == 7 and params["via"] == "token"


def test_an_age_doubt_names_where_it_looked(monkeypatch):
    _session(monkeypatch, None)
    with pytest.raises(KuraError) as e:
        asyncio.run(age.ask(age.Ask(post_ids=[10], reason="age_doubt", evidence={"kind": "height"}),
                            _request(SimpleNamespace(user_id=7)), _Db()))
    assert e.value.status == 422
    out = asyncio.run(age.ask(age.Ask(post_ids=[10], reason="age_doubt", evidence={"kind": "face"}),
                              _request(SimpleNamespace(user_id=7)), _Db()))
    assert out["asked"] == [10]


def test_workers_cannot_write_a_migrated_question():
    with pytest.raises(Exception):
        age.Ask(post_ids=[10], reason="migrated")


def test_the_machine_key_alone_cannot_ask(monkeypatch):
    _session(monkeypatch, None)
    with pytest.raises(KuraError) as e:
        asyncio.run(age.ask(age.Ask(post_ids=[10], reason="judge_flag"), _request(None), _Db()))
    assert e.value.status == 401


def test_a_post_the_owner_answered_not_child_is_not_asked_again(monkeypatch):
    """owner 2026-12-05: 『not child を振っているものを、更に検証に投げないこと』"""
    _session(monkeypatch, None)
    db = _Db(not_child={12})
    out = asyncio.run(age.ask(age.Ask(post_ids=[10, 12], reason="judge_flag"), _request(SimpleNamespace(user_id=7)), db))
    assert out["asked"] == [10] and out["refused_owner_answered_not_child"] == [12] and out["refused_reason"]
    _sql, params = next(c for c in db.calls if c[0].startswith("INSERT INTO age_question"))
    assert params["ids"] == [10]


def test_the_databases_refusal_of_a_reask_is_a_409():
    """0236 refuses a question on an answered post with SQLSTATE 23514 (a race past the API's own check)."""
    exc = SimpleNamespace(orig=SimpleNamespace(sqlstate="23514", __str__=lambda self: "answered not_child"))
    refusal = age._refusal(exc)
    assert refusal is not None and refusal.status == 409 and refusal.error == "age_owner_already_answered"


def test_the_asker_is_read_from_the_mapped_user_id():
    """12-05: POST /api/age/questions with an agent's token was a 500 — the ORM User maps the id column as user_id."""
    import asyncio
    from types import SimpleNamespace
    from api.db.models import User
    from api.routers import age
    assert hasattr(User, "user_id") and not hasattr(User, "id")
    user = User(user_id=7, name="primary-cc-2")
    request = SimpleNamespace(state=SimpleNamespace(kura_authenticated_user=user), headers={}, cookies={})

    async def no_session(request, db):
        return None
    orig = age._session_user
    age._session_user = no_session
    try:
        assert asyncio.run(age._asker(request, None)) == (7, "token")
    finally:
        age._session_user = orig
