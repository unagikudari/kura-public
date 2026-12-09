

def test_a_ddl_range_already_done_on_the_replica_is_recorded_as_done(tmp_path):
    from types import SimpleNamespace
    from api import replica_propagation as rp
    run = lambda *a, **k: SimpleNamespace(returncode=0, stdout="1\n0221\n", stderr="")
    doc = rp.propagate("0220", "0221", revisions=[("0221", "ALTER TABLE x ADD c int")], hosts=["trainer"],
                       run=run, state_path=tmp_path / "s.json")
    assert doc["state"] == "stamped" and doc["applied_ahead"] is True
