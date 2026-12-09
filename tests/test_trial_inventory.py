"""The worker-trial inventory must run what production runs (tagger/trial_inventory.py)."""
from tagger.trial_inventory import drift, fleet_drift

V = "/home/w/.local/share/kura-tagger/venv-cuda"
DECLARED = {"venv": V, "env": {"LD_LIBRARY_PATH": "/libs", "KURA_TAGGER_YIELD_FLAG": "/f"}}


def trial(**env):
    return {"venv": V, "env": {"LD_LIBRARY_PATH": "/libs", **env}}


def test_a_trial_that_runs_production_has_no_drift():
    assert drift("nodec", trial(KURA_ARTIFACT_DIR="/a", KURA_AUTOTAG_RELEASE_CACHE="/c", KURA_CL2_THREADS="2",
                               KURA_CL2_PROVIDER="CPUExecutionProvider"), DECLARED) == []


def test_the_nodec_shape_of_2026_11_29_is_drift():
    old = {"venv": "/home/w/kindle-capture-venv",
           "env": {"KURA_CL2_PROVIDER": "CUDAExecutionProvider", "PYTHONPATH": "/overlay", "LD_LIBRARY_PATH": "/other"}}
    found = drift("nodec", old, DECLARED, worker={"provider": "CUDAExecutionProvider"},
                  expected_provider="CPUExecutionProvider")
    assert any("venv" in f for f in found)
    assert any("LD_LIBRARY_PATH" in f for f in found)
    assert any("KURA_CL2_PROVIDER" in f for f in found)
    assert any("PYTHONPATH" in f for f in found)
    assert any("expected to run CPUExecutionProvider" in f for f in found)


def test_an_overlay_or_a_missing_declared_variable_is_drift():
    assert drift("nodeb", trial(PYTHONPATH="/pillow-13"), DECLARED) == [
        "nodeb: the trial adds PYTHONPATH='/pillow-13', which production does not run with"]
    assert drift("nodeb", {"venv": V, "env": {}}, DECLARED) == ["nodeb: LD_LIBRARY_PATH is deployed but not in the trial"]


def test_the_yield_variables_belong_to_the_worker():
    assert drift("nodec", trial(), DECLARED) == []  # the trial does not inherit the flag
    assert drift("nodec", trial(KURA_TAGGER_YIELD_FLAG="/f"), DECLARED) == ["nodec: the trial sets the worker's KURA_TAGGER_YIELD_FLAG"]


def test_hiding_gpus_is_fine_only_where_production_runs_on_cpu():
    assert drift("primary", trial(CUDA_VISIBLE_DEVICES=""), DECLARED, expected_provider="CPUExecutionProvider") == []
    assert drift("desk", trial(CUDA_VISIBLE_DEVICES=""), DECLARED, expected_provider="CUDAExecutionProvider")


def test_only_trialled_hosts_are_checked_and_unknown_ones_are_named():
    settings = {"workers": [{"host": "nodec", "provider": "CPUExecutionProvider"}, {"host": "ghost", "provider": "x"}]}
    assert fleet_drift({"nodec": trial(), "desk": {"venv": "/elsewhere"}}, settings,
                       {"nodec": DECLARED, "desk": DECLARED}, {"nodec": "CPUExecutionProvider"}) == [
        "ghost: trialled but not in the trial inventory"]


def test_the_thermal_yield_flag_is_the_workers_not_the_trials():
    """p52 2026-11-29: the thermal guard's flag parks the worker; a trial neither needs nor sets it."""
    from tagger.trial_inventory import drift
    declared = {"venv": "/v", "env": {"KURA_TAGGER_YIELD_THERMAL_FLAG": "/s/thermal-yield"}}
    assert drift("p52", {"venv": "/v", "env": {}}, declared) == []
    assert drift("p52", {"venv": "/v", "env": {"KURA_TAGGER_YIELD_THERMAL_FLAG": "/s/x"}}, declared) == [
        "p52: the trial sets the worker's KURA_TAGGER_YIELD_THERMAL_FLAG"]


def test_the_expected_provider_is_per_host_and_profile():
    """0221: primary/full and primary/wd14 each have their own expected provider."""
    from tagger.trial_inventory import fleet_drift
    node = {"venv": "/v", "env": {}}
    settings = {"workers": [{"host": "primary", "profile": "full", "provider": "CPUExecutionProvider"},
                            {"host": "primary", "profile": "wd14", "provider": "CUDAExecutionProvider"}]}
    expected = {("primary", "full"): "CPUExecutionProvider", ("primary", "wd14"): "CPUExecutionProvider"}
    assert fleet_drift({"primary": node}, settings, {"primary": node}, expected) == [
        "primary: the trial declares provider CUDAExecutionProvider, the node is expected to run CPUExecutionProvider"]
