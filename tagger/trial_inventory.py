"""Does the trial inventory run what production runs? (kuralead 2026-11-29)

A worker trial proves a candidate on a node's production configuration. Its settings live
node-local on the canonical node (KURA_TAGGER_TRIAL_NODE_INVENTORY, KURA_TAGGER_WORKER_TRIAL_PLAN
in ~/.config/kura-tagger/qualification.env), apart from the deployment in git
(tagger/deploy/nodes.json). On 2026-11-29 they had drifted: nodec's trial ran a borrowed venv
with the character model on CUDA while production ran it on CPU, so a passing trial was
recorded as a configuration mismatch, and greyscale waited on it.

``drift`` lists every difference that changes what runs. Allowed: data locations, the trial's
own thread count, a character-model provider equal to production's, and hiding GPUs on a node
production runs on CPU. Not allowed: another venv, a missing or different declared variable,
code or library overlays (PYTHONPATH, LD_LIBRARY_PATH), a declared provider other than the
node's expected one. The yield variables belong to the worker, not to its trial.
"""
from __future__ import annotations

from typing import Mapping

YIELD_KEYS = {"KURA_TAGGER_YIELD_FLAG", "KURA_TAGGER_YIELD_COMFYUI", "KURA_TAGGER_YIELD_QUIET_S",
              "KURA_TAGGER_YIELD_FLAG_MAX_S", "KURA_TAGGER_YIELD_THERMAL_FLAG",
              "KURA_TAGGER_YIELD_LEARNING_FLAG"}
DATA_KEYS = {"KURA_ARTIFACT_DIR", "KURA_AUTOTAG_RELEASE_CACHE", "KURA_MODELS_DIR"}
RESOURCE_KEYS = {"KURA_CL2_THREADS"}
CPU = "CPUExecutionProvider"


def drift(host: str, trial: Mapping, declared: Mapping, *, worker: Mapping | None = None,
          expected_provider: str | None = None) -> list[str]:
    """Differences between a node's trial inventory row and its declaration (empty: none)."""
    out = []
    if trial.get("venv") != declared.get("venv"):
        out.append(f"{host}: venv {trial.get('venv')} is not the deployed {declared.get('venv')}")
    tenv, denv = dict(trial.get("env") or {}), dict(declared.get("env") or {})
    for key, value in sorted(denv.items()):
        if key in YIELD_KEYS:
            continue
        if key not in tenv:
            out.append(f"{host}: {key} is deployed but not in the trial")
        elif tenv[key] != value:
            out.append(f"{host}: {key}={tenv[key]!r} in the trial, {value!r} deployed")
    for key, value in sorted(tenv.items()):
        if key in YIELD_KEYS:
            out.append(f"{host}: the trial sets the worker's {key}")
        elif key in denv or key in DATA_KEYS or key in RESOURCE_KEYS:
            continue
        elif key == "KURA_CL2_PROVIDER" and value == denv.get(key, CPU):
            continue
        elif key == "CUDA_VISIBLE_DEVICES" and value == "" and expected_provider in (None, CPU) \
                and denv.get("KURA_CL2_PROVIDER", CPU) == CPU:
            continue
        else:
            out.append(f"{host}: the trial adds {key}={value!r}, which production does not run with")
    if worker is not None and expected_provider and worker.get("provider") != expected_provider:
        out.append(f"{host}: the trial declares provider {worker.get('provider')}, "
                   f"the node is expected to run {expected_provider}")
    return out


def fleet_drift(inventory: Mapping, settings: Mapping, declared: Mapping,
                expected: Mapping[tuple[str, str], str | None]) -> list[str]:
    """Every trialled worker (the automatic trial settings' workers) against the deployment.

    ``expected``: the expected provider per (host, profile) (tagger_expected_worker, 0221)."""
    out = []
    for worker in settings.get("workers") or []:
        host = worker["host"]
        if host not in inventory:
            out.append(f"{host}: trialled but not in the trial inventory")
        elif host not in declared:
            out.append(f"{host}: trialled but not deployed (tagger/deploy/nodes.json)")
        else:
            out.extend(drift(host, inventory[host], declared[host], worker=worker,
                             expected_provider=expected.get((host, worker.get("profile")))))
    return out


# 2026-12-03 (kuralead: 「配備と試験が同じ SoT を見るのが正しい」): the trial no longer keeps its own
# copy of a node. What runs comes from tagger/deploy/nodes.json for the (host, profile) worker;
# the node-local trial inventory may only add where the trial keeps its files and how it waits
# for the GPU. A copy had drifted twice (11-29 nodec, 12-02 trainer/nodec), and every drift
# stopped every candidate's publication.
TRIAL_KEYS = {"trial_checkout", "trial_min_free_vram_mib", "trial_requires_yield", "trial_yield_flag",
              "models_dir"}


def resolve(decl: Mapping, env: Mapping) -> dict:
    """@canonical.<key> references, as scripts/tagger_deploy.py renders them."""
    canonical = decl.get("canonical") or {}
    out = {}
    for key, value in env.items():
        if isinstance(value, str) and value.startswith("@canonical."):
            field = value[len("@canonical."):]
            if field not in canonical:
                raise ValueError(f"{key}={value}: nodes.json has no canonical.{field}")
            value = str(canonical[field])
        out[key] = value
    return out


def deployed(decl: Mapping, host: str, profile: str) -> dict:
    """The worker kura-tagger@<profile> on ``host`` as deployed: node plus its instance."""
    node = dict(decl["nodes"][host])
    inst = (node.get("instances") or {}).get(profile) or {}
    env = dict(node.get("env") or {})
    env.update(inst.get("env") or {})
    node["env"] = resolve(decl, env)
    if inst.get("venv"):
        node["venv"] = inst["venv"]
    return node


def trial_node(decl: Mapping, host: str, profile: str, overlay: Mapping | None = None) -> dict:
    """The node a trial runs: the deployed worker plus the trial's own locations and waits."""
    node = deployed(decl, host, profile)
    extra = (overlay or {}).get(host) or {}
    for key in TRIAL_KEYS & set(extra):
        node[key] = extra[key]
    env = dict(node["env"])
    for key, value in (extra.get("env") or {}).items():
        if key in DATA_KEYS or key in RESOURCE_KEYS:
            env[key] = value
    # The yield variables are the worker's (it steps aside for them); the trial does not run with
    # them, it reads them to wait behind the same flags (priority_flags, yield_flag).
    node["yield_env"] = {key: env.pop(key) for key in sorted(YIELD_KEYS & set(env))}
    node["env"] = env
    return node


def runtime(decl: Mapping, host: str, profile: str) -> dict:
    """The device and provider the deployed worker runs (what its trial plan must declare).

    The provider is the weakest of the WD14/head device and the character model's provider,
    as tagger/worker_trial.py measures it (execution_receipt.weakest_provider)."""
    env = deployed(decl, host, profile)["env"]
    device = env.get("KURA_TAGGER_DEVICE", "cpu")
    chars = env.get("KURA_CL2_PROVIDER", CPU)
    provider = CPU if device == "cpu" or chars == CPU else chars
    return {"device": device, "provider": provider}


def priority_flags(node: Mapping) -> list[str]:
    """Flags a trial waits behind: learning (LoRA, measurement) and heat. GPU order (owner):
    LoRA training > measurement > vision judge > tagger; a trial is the tagger's."""
    env = {**(node.get("env") or {}), **(node.get("yield_env") or {})}
    flags = [f for f in (env.get("KURA_TAGGER_YIELD_LEARNING_FLAG") or "").split(":") if f]
    if env.get("KURA_TAGGER_YIELD_THERMAL_FLAG"):
        flags.append(env["KURA_TAGGER_YIELD_THERMAL_FLAG"])
    return flags
