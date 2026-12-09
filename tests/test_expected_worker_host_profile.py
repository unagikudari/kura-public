"""0221: tagger_fleet joins each expected worker to its own heartbeat (host AND profile)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "m0221", Path(__file__).resolve().parents[1] / "api/alembic/versions/0221_expected_worker_host_profile.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_the_key_is_host_and_profile_and_the_fleet_view_joins_on_both():
    assert "PRIMARY KEY (host, profile)" in " ".join(m.UPGRADE)
    view = m.FLEET_BY_HOST_PROFILE
    assert "hb.host = ew.host AND hb.profile = ew.profile" in view
    assert view.rstrip().endswith("ON ns.host = ew.host")  # node state stays per host (published table)
    assert "ew.profile AS expected_profile" in view
    assert m.REPLICA_DDL is None
