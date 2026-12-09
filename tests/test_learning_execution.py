"""The real full schema, application session role, and asyncpg state boundary."""
import asyncio, importlib.util, json, sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).parent))
from test_tagger_learn_live import pg, world as old_world, _queue, _psql, TAG
from sqlalchemy import text
from tagger import learning_execution as execution
from api.tagger_core.transitions import acquire_lease,release_lease

@pytest.fixture
def world(old_world):
    return old_world

def test_payload_survives_connection_loss_and_stale_writer_is_fenced(world):
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            payload={"tag":TAG,"lifecycle_event_id":ev,"metrics":{"x":1}}
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="payload",payload=payload)
        async with world.sessions() as db:
            recovered=await execution.read(db,ev)
            assert recovered["pending_payload"]==payload
            assert recovered["payload_sha256"]==r["payload_sha256"]
            await db.rollback()
            with pytest.raises(Exception,match="learning_revision_changed"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            await db.rollback()
            with pytest.raises(Exception,match="learning_payload_changed"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="payload",
                    payload=dict(payload,metrics={"x":2}))
            await db.rollback()
            await release_lease(db,lease)
        async with world.sessions() as db:
            with pytest.raises(Exception,match="no lease|fencing"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="registration_unavailable")
    asyncio.run(scenario())

def test_backoff_is_database_time_and_not_reset_by_new_controller(world):
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="child_failed")
            assert r["failure_count"]==1
            loaded=await execution.read(db,ev)
            assert not loaded["due"]
            await db.rollback()
            with pytest.raises(Exception,match="learning_backoff_active"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="start")
            await db.rollback()
            with pytest.raises(Exception):
                await db.execute(text("UPDATE tagger_learning_execution SET failure_count=0"))
            await db.rollback()
            await release_lease(db,lease)
    asyncio.run(scenario())

@pytest.mark.parametrize("payload",[{},{"tag":"other","lifecycle_event_id":1},[],None])
def test_invalid_payload_is_not_an_outbox(world,payload):
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            with pytest.raises(Exception,match="learning_payload_invalid"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="payload",payload=payload)
            await db.rollback()
            assert (await execution.read(db,ev))["revision"]==1
            await db.rollback();await release_lease(db,lease)
    asyncio.run(scenario())


def test_wall_clock_expiry_even_inside_old_transaction(world):
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=1)
            await db.execute(text("SELECT now()"))
            await db.execute(text("SELECT pg_sleep(1.1)"))
            with pytest.raises(Exception,match="learning_lease_expired|fencing"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            await db.rollback()
            assert await execution.read(db,ev) is None
    asyncio.run(scenario())

def test_atomic_legacy_import_has_no_started_without_payload_window(world):
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            payload={"tag":TAG,"lifecycle_event_id":ev}
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="import",payload=payload)
            assert r["revision"]==1 and r["pending_payload"]==payload
            await release_lease(db,lease)
        async with world.sessions() as db:
            r=await execution.read(db,ev)
            assert r["state"]=="registration_pending"
    asyncio.run(scenario())

def test_lost_http_ack_settles_without_local_state_or_retraining(world,monkeypatch):
    from tagger import learn
    from test_tagger_learn_live import ARGS,_payload
    ev=asyncio.run(_queue(world.sessions))
    original=learn.post_registration
    def committed_but_reply_lost(payload,lease):
        status,reply=original(payload,lease)
        assert status==200
        raise ConnectionResetError("synthetic lost acknowledgement")
    monkeypatch.setattr(learn,"run_child",lambda *args:{"outcome":"hold","registration":_payload()})
    monkeypatch.setattr(learn,"post_registration",committed_but_reply_lost)
    assert asyncio.run(execution.run(TAG,ev,{},None,ARGS))=="failed"
    monkeypatch.setattr(learn,"run_child",lambda *args:pytest.fail("trained twice"))
    assert asyncio.run(execution.settle_consumed(ARGS))==1
    async def observed():
        async with world.sessions() as db: return await execution.read(db,ev)
    assert asyncio.run(observed())["state"]=="registered"
    assert not world.state_path.exists()
    assert asyncio.run(execution.settle_consumed(ARGS))==0

def test_conflicting_committed_payload_is_not_recovered_as_success(world):
    from tagger import learn
    from test_tagger_learn_live import ARGS,_payload
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            payload=dict(_payload(),lifecycle_event_id=ev)
            await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="import",payload=payload)
        code,_=await asyncio.to_thread(learn.post_registration,dict(payload,artifact_sha256="b"*64),lease)
        assert code==200
        async with world.sessions() as db:await release_lease(db,lease)
        await execution.settle_consumed(ARGS)
        async with world.sessions() as db:
            r=await execution.read(db,ev)
            assert r["state"]=="refused" and r["pending_payload"]==payload
    asyncio.run(scenario())

def test_projection_is_database_only_and_does_not_claim_a_live_worker(world):
    from api.services.learning_execution import current
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            row=await current(db)
            assert row["event"]==ev and row["source"]=="canonical_learning_execution"
            assert row["runtime_verified"] is False and row["fresh"] is False
            await db.rollback();await release_lease(db,lease)
    asyncio.run(scenario())


@pytest.mark.parametrize("explicit_null",[False,True])
def test_null_and_omitted_registration_fields_match_the_api(world,explicit_null):
    from tagger import learn
    from test_tagger_learn_live import ARGS
    async def scenario():
        ev=await _queue(world.sessions)
        payload=dict(tag=TAG,lifecycle_event_id=ev,source_host="box",artifact_ref="/h.pt",artifact_sha256="a"*64)
        if explicit_null:payload.update(metrics=None,gt=None)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="import",payload=payload)
        code,_=await asyncio.to_thread(learn.post_registration,payload,lease)
        assert code==200
        async with world.sessions() as db:await release_lease(db,lease)
        await execution.settle_consumed(ARGS)
        async with world.sessions() as db:
            assert (await execution.read(db,ev))["state"]=="registered"
    asyncio.run(scenario())

def test_externally_consumed_event_without_outbox_does_not_starve_recovery(world):
    from tagger import learn
    from test_tagger_learn_live import ARGS,_payload
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
        code,_=await asyncio.to_thread(learn.post_registration,dict(_payload(),lifecycle_event_id=ev),lease)
        assert code==200
        async with world.sessions() as db:await release_lease(db,lease)
        assert await execution.settle_consumed(ARGS)==1
        assert await execution.settle_consumed(ARGS)==0
        async with world.sessions() as db:
            r=await execution.read(db,ev)
            assert r["state"]=="settled" and r["pending_payload"] is None
    asyncio.run(scenario())

def test_temporary_human_hold_does_not_permanently_finish_execution(world):
    from tagger import learn
    from test_tagger_learn_live import ARGS
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            await release_lease(db,lease)
    asyncio.run(scenario())
    _psql(world.url,"SET SESSION AUTHORIZATION kura",
        "SELECT tagger_governed_record_candidate_disposition('boat','defer','owner','pause','owner','human',now()+interval '1 day',NULL,NULL)")
    # The branch returns human for a standing temporary disposition.
    async def held():
        async with world.sessions() as db:
            ev=(await db.execute(text("SELECT event_id FROM tagger_learning_execution"))).scalar_one()
        assert await execution.run(TAG,ev,{},None,ARGS)=="human"
        async with world.sessions() as db:
            assert (await execution.read(db,ev))["state"]=="measuring"
    asyncio.run(held())


def test_two_controllers_cannot_advance_the_same_revision(world):
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
        async def start():
            async with world.sessions() as db:
                try:
                    await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
                    return "started"
                except Exception as exc:
                    assert "learning_revision_changed" in str(exc)
                    return "stale"
        assert sorted(await asyncio.gather(start(),start()))==["stale","started"]
        async with world.sessions() as db:
            assert (await execution.read(db,ev))["revision"]==1
            assert (await db.execute(text("SELECT count(*) FROM tagger_learning_execution_event"))).scalar_one()==1
            await db.rollback();await release_lease(db,lease)
    asyncio.run(scenario())


def test_pending_event_cannot_be_settled_and_payload_cannot_bypass_backoff(world):
    async def scenario():
        ev=await _queue(world.sessions)
        async with world.sessions() as db:
            lease=await acquire_lease(db,"lifecycle:"+TAG,lease_seconds=60)
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=None,action="start")
            with pytest.raises(Exception,match="learning_event_still_pending"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="settle")
            await db.rollback()
            r=await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="child_failed")
            with pytest.raises(Exception,match="learning_backoff_active"):
                await execution.step(db,tag=TAG,event_id=ev,lease=lease,previous=r,action="payload",
                    payload={"tag":TAG,"lifecycle_event_id":ev})
            await db.rollback()
            assert (await execution.read(db,ev))["revision"]==2
            await db.rollback();await release_lease(db,lease)
    asyncio.run(scenario())


def test_migration_preserves_canonical_only_and_application_acl(world):
    policy = pytest.importorskip('replication.publication_policy')   # the replica topology is private: absent in the public tree
    CANONICAL_ONLY_TABLES = policy.CANONICAL_ONLY_TABLES
    tables=("tagger_learning_execution","tagger_learning_execution_event")
    assert set(tables)<=CANONICAL_ONLY_TABLES
    topology=(Path(__file__).parents[1]/"replication/kura_topology.sql").read_text()
    for table in tables:
        assert "'"+table+"'" in topology
        assert _psql(world.url,"SELECT tableowner FROM pg_tables WHERE tablename='"+table+"'")=="kura_reconciler"
        assert _psql(world.url,"SELECT has_table_privilege('kura','"+table+"','SELECT')")== "t"
        for privilege in ("INSERT","UPDATE","DELETE","TRUNCATE"):
            assert _psql(world.url,"SELECT has_table_privilege('kura','"+table+"','"+privilege+"')")=="f"
    assert _psql(world.url,"SELECT count(*) FROM pg_publication_tables WHERE tablename IN ('tagger_learning_execution','tagger_learning_execution_event')")=="0"


def test_replica_without_support_table_has_no_learning_observation(pg):
    from full_schema import load
    from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
    from sqlalchemy.pool import NullPool
    from api.services.learning_execution import current
    url=load(*pg)
    _psql(url,"ALTER ROLE kura LOGIN")
    async def scenario():
        engine=create_async_engine(url.replace("postgres@","kura@",1),poolclass=NullPool)
        try:
            async with async_sessionmaker(engine)() as db:
                assert await current(db) is None
                assert (await db.execute(text("SELECT 1"))).scalar_one()==1
        finally:
            await engine.dispose()
    asyncio.run(scenario())


def test_parallel_worker_routing_keeps_assignment_and_lifecycle_lease(world, monkeypatch, tmp_path):
    from threading import Event
    from types import SimpleNamespace

    from tagger import dedicated_protocol, learn, remote_learning

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    nodeb = SimpleNamespace(lease_hours=8, worker_profile={"host": "nodeb"})
    p52 = SimpleNamespace(lease_hours=8, worker_profile={"host": "p52"})
    started, resume = Event(), Event()

    def measure(tag, event, timeout, args):
        assert args is nodeb
        started.set()
        assert resume.wait(10)
        return {"outcome": "failed"}

    monkeypatch.setattr(learn, "run_child", measure)

    async def scenario():
        event = await _queue(world.sessions)
        root = remote_learning.job_root(TAG, event)
        root.mkdir(parents=True)
        dedicated_protocol.write_once(root / "inputs.json", {
            "schema": "tagger-dispatch-inputs/1",
            "tag": TAG,
            "event": event,
            "worker": nodeb.worker_profile,
        })
        assert await execution.run(TAG, event, {}, None, p52) == "other_worker"
        async with world.sessions() as db:
            assert await execution.read(db, event) is None

        main = asyncio.create_task(execution.run(TAG, event, {}, None, nodeb))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            assert await execution.run(TAG, event, {}, None, p52) == "busy"
        finally:
            resume.set()
            assert await main == "failed"
        async with world.sessions() as db:
            assert (await execution.read(db, event))["state"] == "retry_wait"

    asyncio.run(scenario())


def test_interrupted_attempt_goes_back_to_candidate_instead_of_retrying(world, monkeypatch):
    """2026-11-29 smegma: a remote attempt that ran out of time cannot be resumed in place,
    so it is concluded — the event settles and the tag returns to candidate with the
    progress in the reason; nothing waits in back-off for a retry that cannot finish."""
    from tagger import learn
    from test_tagger_learn_live import ARGS
    ev = asyncio.run(_queue(world.sessions))
    info = {"stage": "measure", "features_done": 9308, "features_total": 12499, "unit_result": "timeout"}
    monkeypatch.setattr(learn, "run_child", lambda *args: {"outcome": "interrupted", "registration": None,
                                                           "interruption": info})
    assert asyncio.run(execution.run(TAG, ev, {}, None, ARGS)) == "settled"

    async def observed():
        async with world.sessions() as db:
            row = await execution.read(db, ev)
            last = (await db.execute(text(
                "SELECT to_stage, reason FROM tagger_lifecycle_event WHERE tag_id=:t "
                "ORDER BY occurred_at DESC, id DESC LIMIT 1"), {"t": row["tag_id"]})).mappings().one()
            return row, dict(last)
    row, last = asyncio.run(observed())
    assert row["state"] == "settled" and row["failure_count"] == 0
    assert last["to_stage"] == "candidate"
    assert last["reason"] == ("interrupted: measure stopped at 9308/12499 features (timeout); "
                              "a new training event resumes from these features")


def test_an_unreachable_worker_is_tried_again_without_counting_a_failure(world, monkeypatch):
    """2026-11-29: p52's controller lost ssh to its worker for ten seconds twice; each became a
    failure with back-off. A node that does not answer is not a failed measurement."""
    from tagger import learn
    from test_tagger_learn_live import ARGS
    ev = asyncio.run(_queue(world.sessions))
    monkeypatch.setattr(learn, "run_child", lambda *args: {"outcome": "unreachable", "reason": "CalledProcessError",
                                                          "detail": "ssh exit 255", "registration": None})
    assert asyncio.run(execution.run(TAG, ev, {}, None, ARGS)) == "unreachable"

    async def observed():
        async with world.sessions() as db:
            return await execution.read(db, ev)
    row = asyncio.run(observed())
    assert row["state"] == "measuring" and row["failure_count"] == 0 and row["retry_after"] is None


def test_a_failure_kura_caused_can_be_forgiven_with_its_reason(world):
    """0224 (renumbered from 0222 at merge; owner's superuser upgrade): 'forgive' lowers failure_count, lifts the backoff, keeps why."""
    import importlib.util as iu
    spec = iu.spec_from_file_location("m0222", Path(__file__).resolve().parents[1] / "api/alembic/versions/0224_learning_forgive.py")
    m = iu.module_from_spec(spec); spec.loader.exec_module(m)
    _psql(world.url, *["SET SESSION AUTHORIZATION kura_reconciler; " + sql for sql in (*m.UPGRADE, m.FUNCTION)])

    async def scenario():
        ev = await _queue(world.sessions)
        async with world.sessions() as db:
            lease = await acquire_lease(db, "lifecycle:" + TAG, lease_seconds=60)
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=None, action="start")
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=r, action="child_failed")
            assert r["failure_count"] == 1 and r["retry_after"] is not None
            with pytest.raises(Exception, match="learning_forgive_invalid"):
                await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=r, action="forgive",
                                     payload={"forgive": 1, "why": "x"})
        async with world.sessions() as db:
            await release_lease(db, lease)
        async with world.sessions() as db:
            lease = await acquire_lease(db, "lifecycle:" + TAG, lease_seconds=60)
            r = await execution.read(db, ev)
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=r, action="forgive",
                                     payload={"forgive": 1, "why": "stale refusal copy (1.390.0)"})
            assert r["failure_count"] == 0 and r["state"] == "retry_wait" and r["reason"] == "forgiven"
            r = await execution.step(db, tag=TAG, event_id=ev, lease=lease, previous=r, action="start")
            assert r["state"] == "measuring"
            rows = (await db.execute(text("SELECT reason FROM tagger_learning_execution_event WHERE event_id=:e ORDER BY revision"),
                                     {"e": ev})).scalars().all()
            assert rows[1] == "child_failed" and rows[2] == "forgiven"
            why = (await db.execute(text("SELECT forgiven, why FROM tagger_learning_forgiveness WHERE event_id=:e"), {"e": ev})).one()
            assert tuple(why) == (1, "stale refusal copy (1.390.0)")
    asyncio.run(scenario())
