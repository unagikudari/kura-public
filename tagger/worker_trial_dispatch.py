"""Stage and start an isolated candidate trial using declared worker settings."""

import hashlib
import json
from pathlib import Path
import re
import socket
from subprocess import SubprocessError

from . import dedicated_protocol as protocol
from .head_policy import proposed_policy
from .node_declaration import load as _declaration
from .remote_learning import REPO, RSYNC_SSH, command, ssh


def _worker_command(worker, args, *, timeout=60):
    if worker["host"] == socket.gethostname():
        return command(args, timeout=timeout)
    return ssh(worker, args, timeout=timeout)


def _has_result(worker, directory):
    return _worker_command(worker, ["sh", "-c", 'if [ -e "$1" ] || [ -L "$1" ]; then printf present; fi',
                        "sh", str(directory / "result.json")]) == "present"


FAILURE_SCHEMA = "tagger-worker-runtime-trial-failure/1"
ACK_SUFFIX = ".yielded"  # tagger/gpu_yield.py: the worker waits on the raised flag


def yield_flag(host, node, *, declared=None):
    """The node's worker yield flag (tagger/gpu_yield.py), or None when it declares none.

    The trial inventory may name it (``trial_yield_flag``); otherwise it is the worker's own
    ``KURA_TAGGER_YIELD_FLAG`` from the deployment declaration (tagger/deploy/nodes.json)."""
    flag = (node.get("trial_yield_flag") or (node.get("yield_env") or {}).get("KURA_TAGGER_YIELD_FLAG")
            or (node.get("env") or {}).get("KURA_TAGGER_YIELD_FLAG"))
    if not flag:
        if declared is None:
            declared = _declaration()["nodes"]
        flag = ((declared.get(host) or {}).get("env") or {}).get("KURA_TAGGER_YIELD_FLAG")
    if not flag:
        return None
    path = Path(flag)
    if not path.is_absolute() or ".." in path.parts:
        raise protocol.ProtocolError("worker yield flag path invalid")
    return path


def raise_yield(worker, flag, plan_sha256):
    """Ask the node's worker to give up the GPU for this trial; refreshed on every tick."""
    _worker_command(worker, ["sh", "-c", 'mkdir -p "$(dirname "$1")" && printf %s "$2" > "$1"',
                             "sh", str(flag), plan_sha256], timeout=10)


def clear_yield(worker, flag, plan_sha256):
    """Clear the flag, only when this trial raised it (another trial's flag is left alone)."""
    _worker_command(worker, ["sh", "-c", '[ "$(cat "$1" 2>/dev/null)" = "$2" ] && rm -f "$1"; true',
                             "sh", str(flag), plan_sha256], timeout=10)


def _worker_yielded(worker, flag):
    return _worker_command(worker, ["sh", "-c", 'if [ -e "$1" ]; then printf yes; fi', "sh",
                                    str(flag) + ACK_SUFFIX], timeout=10) == "yes"


def _failure(worker, directory, plan):
    """The worker's own reason for a failed trial, when it could write one."""
    try:
        raw = _worker_command(worker, ["sh", "-c", 'head -c 4097 "$1" 2>/dev/null || true',
                                       "sh", str(directory / "failure.json")])
    except (OSError, SubprocessError):
        return None  # a diagnostic read never changes the failed observation
    if not raw or len(raw.encode("utf-8")) > 4096:
        return None
    try:
        doc = json.loads(raw)
        body = {k: v for k, v in doc.items() if k != "sha256"}
    except (ValueError, AttributeError):
        return None
    if (doc.get("schema") != FAILURE_SCHEMA or doc.get("sha256") != protocol.digest(body)
            or doc.get("plan_sha256") not in (None, plan["sha256"])):
        return None
    return {"kind": str(doc.get("kind"))[:80], "reason": str(doc.get("reason"))[:300],
            "observed_at": str(doc.get("observed_at"))[:40]}


def _restore_images(manifest, directory):
    from . import display_bytes, vnext_arms
    from .dedicated_qualification import stage_worker_trial_images

    conn = vnext_arms.connect_primary()
    try:
        conn.set_session(readonly=True)
        def load(ids):
            return display_bytes.load(lambda sql, args: vnext_arms.q(conn, sql, args), ids)
        stage_worker_trial_images(load, manifest, directory)
    finally:
        conn.close()


def _trial_node(host, profile, node_inventory=None):
    """The deployed worker (tagger/deploy/nodes.json) plus the trial's own locations, or None."""
    from .trial_inventory import trial_node

    decl = _declaration()
    node = decl["nodes"].get(host)
    if node is None or profile not in node["profiles"]:
        return None
    overlay = json.loads(Path(node_inventory).read_text())["nodes"] if node_inventory else {}
    return trial_node(decl, host, profile, overlay)


def _raised(worker, flags):
    """The priority flags that are up on the node (learning, heat)."""
    if not flags:
        return []
    out = _worker_command(worker, ["sh", "-c", 'for f in "$@"; do [ -e "$f" ] && printf "%s\\n" "$f"; done; true',
                                   "sh", *map(str, flags)], timeout=10)
    return [line for line in out.splitlines() if line]


def dispatch(trial_dir, plan_path, *, node_inventory=None):
    from .trial_inventory import priority_flags

    plan = protocol.read_verified(plan_path, "tagger-worker-runtime-plan/1")
    host = plan["host"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
        raise protocol.ProtocolError("worker trial host invalid")
    profile = plan["profile"]
    node = _trial_node(host, profile, node_inventory)
    if node is None:
        raise protocol.ProtocolError("worker trial node/profile undeclared")

    service_checkout = Path(node["checkout"])
    worker = {"host": host}
    if node.get("trial_checkout") == "auto":
        checkout = _auto_trial_checkout(worker, node, service_checkout, Path(trial_dir), plan)
    else:
        checkout = Path(node.get("trial_checkout", service_checkout))
    if not checkout.is_absolute() or ".." in checkout.parts:
        raise protocol.ProtocolError("worker trial checkout path invalid")
    remote = Path(node["home"]) / ".local/state/kura-tagger/worker-trials" / plan["sha256"]
    unit = "kura-worker-trial-" + plan["sha256"][:24] + ".service"
    # A surviving unit is authoritative even if the launch SSH reply was lost.
    state = _worker_command(worker, ["systemctl", "--user", "show", unit, "--property=LoadState", "--value"])
    if state != "not-found" or _has_result(worker, remote):
        return {"host": host, "unit": unit, "directory": str(remote), "state": "already_submitted"}
    active = _worker_command(worker, ["systemctl", "--user", "list-units", "--plain", "--no-legend",
                          "--state=activating,running", "kura-worker-trial-*.service"])
    if active:
        return {"host": host, "unit": unit, "directory": str(remote), "state": "busy"}
    # The tagger is last on the GPU (LoRA training > measurement > judge > tagger): a trial
    # waits while the node is learning or hot, the same flags its worker yields to.
    raised = _raised(worker, priority_flags(node))
    if raised:
        return {"host": host, "unit": unit, "directory": str(remote), "state": "waiting_priority",
                "flags": raised}
    flag = yield_flag(host, node)
    if flag is not None:
        # The worker's flag up for someone else (trainer's vision judge) outranks a trial too;
        # a trial writes its plan sha256 there, so another trial's flag is "busy" below.
        # The judge's flag is an empty file it touches (trainer-vision-judge-flag.service).
        holder = _worker_command(worker, ["sh", "-c", '[ -e "$1" ] && { printf =; cat "$1"; }; true',
                                          "sh", str(flag)], timeout=10).strip()
        if holder and not re.fullmatch(r"=[0-9a-f]{64}", holder):
            return {"host": host, "unit": unit, "directory": str(remote), "state": "waiting_priority",
                    "flags": [str(flag)]}
    min_free = node.get("trial_min_free_vram_mib")
    if min_free is not None:
        if type(min_free) is not int or min_free < 1:
            raise protocol.ProtocolError("worker trial VRAM floor invalid")
        free = _worker_command(worker, [
            "nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits",
        ], timeout=10).strip()
        if not free.isascii() or not free.isdecimal():
            raise protocol.ProtocolError("worker trial requires one observable NVIDIA GPU")
        if int(free) < min_free:
            # Waiting alone never ends while the worker holds the VRAM: ask it to yield.
            if flag is not None:
                raise_yield(worker, flag, plan["sha256"])
            return {"host": host, "unit": unit, "directory": str(remote),
                    "state": "waiting_capacity", "free_vram_mib": int(free),
                    "required_vram_mib": min_free, "yield_requested": flag is not None}
    if node.get("trial_requires_yield", False):
        worker_state = _worker_command(worker, [
            "systemctl", "--user", "show", f"kura-tagger@{profile}.service",
            "--property=LoadState,ActiveState", "--value",
        ], timeout=10).splitlines()
        # Stopped, or waiting on the raised flag without models (its acknowledgement).
        yielded = set(worker_state) == {"loaded", "inactive"} or (
            flag is not None and _worker_yielded(worker, flag))
        if not yielded:
            if flag is not None:
                raise_yield(worker, flag, plan["sha256"])
            return {"host": host, "unit": unit, "directory": str(remote),
                    "state": "waiting_yield", "yield_requested": flag is not None}
    memory = plan["memory_limit_bytes"]
    deadline = plan["deadline_s"]
    quota = plan["threads"]
    if (type(memory) is not int or not 1024**3 <= memory <= 16 * 1024**3
            or type(deadline) is not int or not 1 <= deadline <= 3600
            or type(quota) is not int or not 1 <= quota <= 8):
        raise protocol.ProtocolError("worker trial resource budget invalid")
    root = Path(trial_dir)
    manifest_path = root / "worker-trial-inputs.json"
    manifest = protocol.read_verified(manifest_path, "tagger-worker-trial-inputs/1")
    if manifest["sha256"] != plan["inputs_sha256"]:
        raise protocol.ProtocolError("worker trial transfer inputs mismatch")
    records = manifest["examples"]
    ids = [row["post_id"] for row in records]
    image_dir = root / "worker-trial-images"
    if (not 2 <= len(ids) <= 64 or any(type(i) is not int or i < 1 for i in ids)
            or len(ids) != len(set(ids)) or image_dir.is_symlink()):
        raise protocol.ProtocolError("worker trial transfer population invalid")
    images = [image_dir / f"{i}.bin" for i in ids]
    if any(path.is_symlink() for path in images):
        raise protocol.ProtocolError("worker trial image symlink")
    if any(not path.is_file() for path in images):
        _restore_images(manifest, image_dir)
    _worker_command(worker, ["git", "-C", str(checkout), "diff", "--quiet", "HEAD"])
    tree = _worker_command(worker, ["git", "-C", str(checkout), "ls-tree", "-r", "HEAD"])
    if hashlib.sha256((tree + "\n").encode()).hexdigest() != plan["source_sha256"]:
        raise protocol.ProtocolError("worker trial source not installed on target")
    _worker_command(worker, ["mkdir", "-p", "-m", "700", str(remote / "images")])
    rsync = ["rsync", "-a", "--ignore-existing", "--chmod=D700,F600"]
    prefix = ""
    if host != socket.gethostname():
        rsync.extend(("-e", RSYNC_SSH))
        prefix = host + ":"
    for source, destination in ((plan_path, remote / "plan.json"),
                                (manifest_path, remote / "inputs.json")):
        command([*rsync, str(source), prefix + str(destination)], timeout=120)
    command([*rsync, *map(str, images), prefix + str(remote / "images") + "/"], timeout=120)
    args = [
        "systemd-run", "--user", "--quiet", "--remain-after-exit", "--unit", unit,
        "--working-directory", str(checkout),
        "--property", "EnvironmentFile=" + str(service_checkout / "tagger/env"),
        "--property", f"MemoryMax={memory}", "--property", f"RuntimeMaxSec={deadline}s",
        "--property", f"CPUQuota={quota * 100}%", "--property", "Nice=15",
        "--property", "IOSchedulingClass=idle",
        "--setenv", "KURA_MODELS_DIR=" + node["models_dir"],
        "--setenv", "TAGGER_PROFILE=" + profile,
        "--setenv", "HF_HUB_OFFLINE=1",
    ]
    for name, value in sorted(node.get("env", {}).items()):
        args.extend(("--setenv", f"{name}={value}"))
    args.extend([
        "/usr/bin/flock", "--nonblock", str(remote.parent / "host-trial.lock"),
        str(Path(node["venv"]) / "bin/python"), "-m", "tagger.worker_trial",
        "--plan", str(remote / "plan.json"), "--inputs", str(remote / "inputs.json"),
        "--images", str(remote / "images"), "--output", str(remote / "result.json"),
    ])
    _worker_command(worker, args, timeout=30)
    return {"host": host, "unit": unit, "directory": str(remote), "state": "submitted"}


def collect(submission, plan_path):
    """Read a probe result once its actual unit has completed successfully."""
    plan = protocol.read_verified(plan_path, "tagger-worker-runtime-plan/1")
    host = submission["host"]
    unit = submission["unit"]
    directory = Path(submission["directory"])
    if (host != plan["host"] or unit != "kura-worker-trial-" + plan["sha256"][:24] + ".service"
            or directory.name != plan["sha256"]):
        raise protocol.ProtocolError("worker trial submission binding mismatch")
    worker = {"host": host}
    raw = _worker_command(worker, ["systemctl", "--user", "show", unit,
                       "--property=LoadState,ActiveState,SubState,Result,ExecMainStatus"])
    status = dict(line.split("=", 1) for line in raw.splitlines() if "=" in line)
    if status.get("LoadState") == "not-found":
        # The worker atomically writes the receipt as its final action.
        # Transient units can disappear on restart while the receipt survives.
        if not _has_result(worker, directory):
            return {"state": "missing"}
    else:
        if (status.get("ActiveState") == "failed"
                or status.get("Result") not in (None, "", "success")):
            failed = {"state": "failed", "result": status.get("Result")}
            reason = _failure(worker, directory, plan)
            return dict(failed, failure=reason) if reason else failed
        if status.get("SubState") != "exited" or status.get("ExecMainStatus") != "0":
            return {"state": "running"}
    raw = _worker_command(worker, ["head", "-c", "65537", str(directory / "result.json")])
    if len(raw.encode("utf-8")) > 65536:
        raise protocol.ProtocolError("worker trial result byte budget exceeded")
    result = json.loads(raw)
    body = {k: v for k, v in result.items() if k != "sha256"}
    if (result.get("schema") != "tagger-worker-runtime-trial/1"
            or result.get("sha256") != protocol.digest(body)
            or result.get("plan_sha256") != plan["sha256"]):
        raise protocol.ProtocolError("worker trial result binding mismatch")
    report = result["report"]
    fields = ("host", "profile", "artifact_sha256", "threshold", "device", "provider",
              "source_sha256", "inventory_sha256", "inputs_sha256", "memory_limit_bytes",
              "threads", "deadline_s", "total")
    if any(report.get(key) != plan[key] for key in fields):
        raise protocol.ProtocolError("worker trial report configuration mismatch")
    return {"state": "collected", "report": report, "receipt_sha256": result["sha256"]}


async def register_result(db, registration_id, result, *, user_id, expected_context_sha256):
    """Persist an assertion through the existing qualification evidence contract."""
    from api.services.qualification_evidence import attach

    if result.get("state") != "collected":
        raise protocol.ProtocolError("worker trial is not complete")
    return await attach(db, registration_id, expected_context_sha256=expected_context_sha256,
                        kind="runtime", report=result["report"], user_id=user_id)


def _release_yield(plan, node_inventory=None):
    """The trial is over (or lost): let the worker back onto the GPU."""
    node = _trial_node(plan["host"], plan["profile"], node_inventory) or {}
    flag = yield_flag(plan["host"], node)
    if flag is not None:
        clear_yield({"host": plan["host"]}, flag, plan["sha256"])


def inventory_problems(plan, node_inventory, expected_provider):
    """Why this trial would not run the node's production configuration (tagger/trial_inventory.py)."""
    from .trial_inventory import drift

    from .trial_inventory import deployed

    decl = _declaration()
    host = plan["host"]
    if host not in decl["nodes"] or plan["profile"] not in decl["nodes"][host]["profiles"]:
        return [f"{host}: not deployed (tagger/deploy/nodes.json)"]
    # The trial node is built from the deployment, so only the trial's own additions and the
    # plan's provider can still differ from production.
    return drift(host, _trial_node(host, plan["profile"], node_inventory),
                 deployed(decl, host, plan["profile"]), worker={"provider": plan.get("provider")},
                 expected_provider=expected_provider)


OOM_RETRIES = 3
_TRIAL_DIR = re.compile(r"/[A-Za-z0-9._/-]*/\.local/state/kura-tagger/worker-trials/[0-9a-f]{64}")


def retry_out_of_memory(marker, submitted, observation, *, command=None):
    """A trial that ran out of GPU memory is a wait for the node, not a verdict on the candidate
    (kuralead 2026-12-05: nodeb's trial of registration 2062 failed on 12-02 with 'HIP out of memory'
    while its worker held the VRAM, and every qualification pass since exited 1 on that one stale
    failure). Reset the worker's unit, drop its scratch directory and move the submission marker
    aside, so the next tick dispatches again — at most OOM_RETRIES times. Returns the attempt
    number, or None when this failure is not retried."""
    if ((observation.get("failure") or {}).get("kind") != "OutOfMemoryError"
            or not isinstance(submitted, dict)):
        return None
    tries = sorted(marker.parent.glob(marker.stem + ".oom-*.json"))
    if len(tries) >= OOM_RETRIES:
        return None
    unit, directory, host = submitted.get("unit"), submitted.get("directory"), submitted.get("host")
    if (not isinstance(unit, str) or not re.fullmatch(r"kura-worker-trial-[0-9a-f]{24}\.service", unit)
            or not isinstance(directory, str) or not _TRIAL_DIR.fullmatch(directory)
            or not isinstance(host, str)):
        return None
    run = command or _worker_command
    worker = {"host": host}
    run(worker, ["systemctl", "--user", "reset-failed", unit])
    run(worker, ["rm", "-rf", "--", directory])
    attempt = len(tries) + 1
    marker.rename(marker.with_name(f"{marker.stem}.oom-{attempt}.json"))
    return attempt


async def run_trial_plan(sessions, declaration, *, state_root, node_inventory=None):
    """Dispatch or collect declared trials without waiting inside the learning tick."""
    import asyncio
    from sqlalchemy import text
    from api.services.qualification_evidence import registration_context
    from api.tagger_core import qualification_evidence as evidence

    user_id = declaration.get("submitter_id")
    entries = declaration.get("trials")
    if (declaration.get("schema") != "tagger-worker-trial-declaration/1"
            or type(user_id) is not int or user_id < 1
            or not isinstance(entries, list) or len(entries) > 16):
        raise protocol.ProtocolError("worker trial declaration invalid")
    results = []
    for entry in entries:
        registration = entry["registration_id"]
        plan_path = Path(entry["plan_path"])
        plan = protocol.read_verified(plan_path, "tagger-worker-runtime-plan/1")
        async with sessions() as db:
            ctx = await registration_context(db, registration)
            metrics = ctx["metrics"]
            expected = (await db.execute(text("""
                SELECT EXISTS (SELECT FROM tagger_expected_worker
                   WHERE host=:host AND profile=:profile AND NOT opportunistic)
            """), {"host": plan["host"], "profile": plan["profile"]})).scalar_one()
            expected_provider = (await db.execute(text(
                "SELECT expected_provider FROM tagger_expected_worker WHERE host=:host AND profile=:profile"
            ), {"host": plan["host"], "profile": plan["profile"]})).scalar_one_or_none()
            if (not expected or not ctx["lifecycle_event_id"]
                    or plan["tag"] != ctx["tag"]
                    or plan["artifact_sha256"] != ctx["artifact_sha256"]
                    or plan["threshold"] != metrics.get("threshold")
                    or plan["inputs_sha256"] != (metrics.get("production_review") or {}).get(
                        "worker_trial_inputs_sha256")):
                raise protocol.ProtocolError("worker trial registration binding mismatch")
        import hashlib
        key = hashlib.sha256(f'{ctx["tag"]}@{ctx["lifecycle_event_id"]}'.encode()).hexdigest()[:24]
        directory = Path(state_root) / key / "received"
        marker = directory / "trial-submissions" / (plan["sha256"] + ".json")
        try:
            if marker.exists():
                submitted = protocol.read_verified(marker, "tagger-worker-trial-submission/1")["submission"]
            else:
                # A trial proves production: never spend a run on a configuration production
                # does not use (2026-11-29, nodec's trial ran the character model on CUDA).
                drifted = await asyncio.to_thread(inventory_problems, plan, node_inventory, expected_provider)
                if drifted:
                    results.append({"registration_id": registration, "host": plan["host"],
                                    "state": "unavailable", "error": "inventory_drift",
                                    "problems": drifted[:8]})
                    continue
                submitted = await asyncio.to_thread(dispatch, directory, plan_path, node_inventory=node_inventory)
                if submitted["state"] in {"busy", "waiting_capacity", "waiting_yield", "waiting_priority"}:
                    results.append({"registration_id": registration, **submitted})
                    continue
                protocol.write_once(marker, {"schema": "tagger-worker-trial-submission/1",
                                             "submission": submitted})
            observation = await asyncio.to_thread(collect, submitted, plan_path)
        except (OSError, ValueError, SubprocessError) as exc:
            results.append({"registration_id": registration, "host": plan["host"],
                            "state": "unavailable", "error": type(exc).__name__})
            continue
        summary = {"registration_id": registration, "host": plan["host"],
                   "state": observation["state"]}
        if observation["state"] in {"collected", "failed", "missing"}:
            try:
                await asyncio.to_thread(_release_yield, plan, node_inventory)
            except (OSError, ValueError, SubprocessError) as exc:
                # A flag left behind goes stale (gpu_yield: 3 h); never lose the result over it.
                summary["yield_release_error"] = type(exc).__name__
        if observation["state"] == "collected":
            async with sessions() as db:
                registered = await register_result(
                    db, registration, observation, user_id=user_id,
                    expected_context_sha256=evidence.digest(ctx),
                )
                await db.commit()
            summary["receipt_sha256"] = registered["receipt_sha256"]
            if "parity" in observation["report"]:
                summary["parity"] = observation["report"]["parity"]
        elif observation["state"] == "missing":
            # Forget admissions lost with the worker's systemd manager.
            # The next tick rechecks the deterministic unit before dispatch.
            marker.unlink(missing_ok=True)
        elif observation["state"] == "failed":
            summary["result"] = observation["result"]
            if observation.get("failure"):
                summary["failure"] = observation["failure"]
            try:
                attempt = await asyncio.to_thread(retry_out_of_memory, marker, submitted, observation)
            except (OSError, ValueError, SubprocessError) as exc:
                attempt, summary["retry_error"] = None, type(exc).__name__
            if attempt is not None:
                summary["state"], summary["attempt"] = "retrying_out_of_memory", attempt
        results.append(summary)
    return results


def build_worker_plans(context, inputs, *, release_id, current_policies,
                       candidate_policy, worker_settings):
    """Bind each configured worker trial to one candidate and serving inventory."""
    tag = context["tag"]
    metrics = context["metrics"]
    review = metrics["production_review"]
    if (inputs["sha256"] != review["worker_trial_inputs_sha256"]
            or inputs["artifact_sha256"] != context["artifact_sha256"]
            or inputs["snapshot_sha256"] != metrics["snapshot_sha256"]
            or inputs["threshold"] != metrics["threshold"]
            or candidate_policy["tag"] != tag
            or candidate_policy["content_sha256"] != context["artifact_sha256"]
            or candidate_policy["threshold"] != metrics["threshold"]):
        raise protocol.ProtocolError("worker plan candidate binding mismatch")
    by_tag = {row["tag"]: row for row in current_policies}
    if len(by_tag) != len(current_policies):
        raise protocol.ProtocolError("worker plan duplicate current policy")
    previous = by_tag.get(tag)
    predecessor = ({key: previous.get(key) for key in (
        "content_sha256", "patch_version", "threshold", "apply_mode", "gate_tags",
    )} if previous else None)
    by_tag[tag] = candidate_policy
    policies = [by_tag[name] for name in sorted(by_tag)]
    inventory_sha = protocol.digest(policies)
    keys = {"host", "profile", "source_sha256", "device", "provider",
            "memory_limit_bytes", "threads", "deadline_s"}
    pairs = set()
    results = []
    for settings in worker_settings:
        if set(settings) != keys:
            raise protocol.ProtocolError("worker plan settings invalid")
        pair = (settings["host"], settings["profile"])
        if pair in pairs:
            raise protocol.ProtocolError("worker plan duplicate worker")
        pairs.add(pair)
        results.append({
            "schema": "tagger-worker-runtime-plan/1", **settings, "tag": tag,
            "release_id": release_id, "policies": policies, "inventory_sha256": inventory_sha,
            "expected_predecessor": predecessor,
            "inputs_sha256": inputs["sha256"], "artifact_sha256": context["artifact_sha256"],
            "threshold": metrics["threshold"], "apply_mode": candidate_policy["apply_mode"],
            "total": len(inputs["examples"]),
        })
    if not results:
        raise protocol.ProtocolError("worker plan inventory empty")
    return results


async def generate_trial_declaration(sessions, settings, *, state_root, policies=None):
    """Find eligible pending candidates and write their immutable worker plans.

    Which candidates are trialled comes from the DB, never from a list in the settings file
    (kuralead 2026-11-29, owner 「二度と特殊化させるな」): every pending registration that passed
    its production check and waits for worker trials, with the serving policy derived from
    its measured threshold and its curated visual domain (derive_candidate_policies). The
    file once listed greyscale alone, so monochrome #1719 waited at 0/4 trials that never ran.
    ``policies`` is for tests that bind a policy before a domain is declared."""
    import asyncio
    from sqlalchemy import text
    from api.routers.tagger import list_head_policies
    from api.services.qualification_evidence import registration_context
    from api.tagger_core.quality_hold import held_names

    if settings.get("candidate_policies"):
        raise protocol.ProtocolError(
            "candidate_policies is retired: trial targets come from the DB; remove it from the settings file")
    workers = settings["workers"]
    if not isinstance(workers, list) or (policies is not None and not isinstance(policies, dict)):
        raise protocol.ProtocolError("automatic worker trial settings invalid")
    pairs = {(row["host"], row["profile"]) for row in workers}
    async with sessions() as db:
        expected = (await db.execute(text("""
            SELECT host, profile FROM tagger_expected_worker WHERE NOT opportunistic
        """))).all()
        if not pairs or pairs != {tuple(row) for row in expected} or len(pairs) != len(workers):
            raise protocol.ProtocolError("automatic worker trial inventory mismatch")
        release = (await db.execute(text("""
            SELECT release_id FROM tagger_release_active WHERE id=1
        """))).scalar_one_or_none()
        if release is None:
            raise protocol.ProtocolError("automatic worker trial active release missing")
        held = await held_names(db)
        if policies is not None:
            policies, undeclared = {t: v for t, v in policies.items() if t not in held}, []
        else:
            policies, undeclared = await derive_candidate_policies(db, exclude=held)
        from .learn import read_priority
        explicit = {tag: True for tag in read_priority() if tag in policies}  # the owner's order first
        found = (await db.execute(text("""
            SELECT r.id, r.tag, c.name AS category,
                   (SELECT coalesce(max(version),0) + 1 FROM tagger_patch WHERE tag_id=r.tag_id) AS version
            FROM tagger_registration_request r
            JOIN tag t ON t.id=r.tag_id
            JOIN tag_category c ON c.id=t.category_id
            WHERE r.tag=ANY(:tags) AND r.status='pending'
              AND r.metrics->'production_review'->>'worker_trial_inputs_sha256' IS NOT NULL
              AND r.id = (SELECT newer.id FROM tagger_registration_request newer
                          WHERE newer.tag_id=r.tag_id ORDER BY requested_at DESC,id DESC LIMIT 1)
            ORDER BY r.id
        """), {"tags": sorted(policies)})).mappings().all()
        candidates, deferred = select_within_trial_cap(found, explicit=explicit,
                                                       worker_count=len(workers))
        declaration = {"schema": "tagger-worker-trial-declaration/1",
                       "submitter_id": settings["submitter_id"], "trials": [], "unavailable": [],
                       "candidate_policies": policies, "undeclared_domain": undeclared,
                       "deferred_by_cap": deferred}
        if not candidates:
            return declaration
        inventory = await list_head_policies(db, require_complete=True)
        current = json.loads(inventory.body)
        # Device and provider are the deployment's, never a second copy in the settings file.
        from .trial_inventory import runtime
        decl = _declaration()
        deployed_workers = [dict(w, **runtime(decl, w["host"], w["profile"])) for w in workers]
        for row in candidates:
            context = await registration_context(db, row["id"])
            key = hashlib.sha256(
                f'{context["tag"]}@{context["lifecycle_event_id"]}'.encode()
            ).hexdigest()[:24]
            directory = Path(state_root) / key / "received"
            manifest_path = directory / "worker-trial-inputs.json"
            review = context["metrics"]["production_review"]
            try:
                if "worker_trial_inputs" in review:
                    manifest = review["worker_trial_inputs"]
                    if (manifest.get("schema") != "tagger-worker-trial-inputs/1"
                            or protocol.digest(manifest) != review["worker_trial_inputs_sha256"]):
                        raise protocol.ProtocolError("registered worker trial inputs mismatch")
                    inputs = protocol.write_once(manifest_path, manifest)
                else:
                    inputs = protocol.read_verified(manifest_path, "tagger-worker-trial-inputs/1")
                row_workers = deployed_workers
                if settings.get("source") == "deployed":
                    source = await asyncio.to_thread(pinned_trial_source, directory)
                    row_workers = [dict(w, source_sha256=source["source_sha256"]) for w in deployed_workers]
            except (OSError, ValueError, SubprocessError) as exc:
                declaration["unavailable"].append({"registration_id": row["id"],
                                                   "error": type(exc).__name__})
                continue
            candidate = proposed_policy(
                policies[row["tag"]], tag=row["tag"], category=row["category"],
                version=row["version"], artifact_sha256=context["artifact_sha256"],
                threshold=context["metrics"]["threshold"],
            )
            for plan in build_worker_plans(context, inputs, release_id=release,
                                          current_policies=current, candidate_policy=candidate,
                                          worker_settings=row_workers):
                path = directory / "trial-plans" / (protocol.digest(plan) + ".json")
                protocol.write_once(path, plan)
                declaration["trials"].append({"registration_id": row["id"], "plan_path": str(path)})
                if len(declaration["trials"]) > 16:
                    raise protocol.ProtocolError("automatic worker trial batch too large")
    return declaration


def select_within_trial_cap(found, *, explicit, worker_count, max_trials=16):
    """One trial per expected worker per candidate and at most ``max_trials`` per
    tick: operator-listed tags first, then derived ones by registration id; the
    rest are returned by tag to wait for a later tick."""
    cap = max(1, max_trials // max(1, worker_count))
    ordered = sorted(found, key=lambda row: (row["tag"] not in explicit, row["id"]))
    return ordered[:cap], [row["tag"] for row in ordered[cap:]]


PENDING_TRIAL_CANDIDATES_SQL = """
SELECT r.tag, r.metrics->>'threshold' AS threshold
FROM tagger_registration_request r
WHERE r.status='pending'
  AND r.metrics->'production_review'->>'worker_trial_inputs_sha256' IS NOT NULL
  AND r.metrics->'production_review'->>'scope' = 'catalog_sample_outside_frozen_gt_groups'
  AND NOT EXISTS (SELECT FROM tagger_candidate_disposition_current d
                  WHERE d.tag = r.tag AND d.disposition IN ('defer', 'dismiss', 'block'))
  AND r.id = (SELECT newer.id FROM tagger_registration_request newer
              WHERE newer.tag_id=r.tag_id ORDER BY requested_at DESC,id DESC LIMIT 1)
ORDER BY r.id
"""


async def derive_candidate_policies(db, *, exclude=frozenset()):
    """Serving policy for each publishable pending candidate, from curated declarations only.

    The visual domain comes from tagger_tag_rule (head_policy.domain_gate_tags);
    a tag without a representable declaration is reported, never given gate_tags=[].
    """
    from sqlalchemy import text
    from .head_policy import apply_mode_for, domain_gate_tags

    derived, undeclared = {}, []
    for row in (await db.execute(text(PENDING_TRIAL_CANDIDATES_SQL))).mappings():
        tag = row["tag"]
        if tag in exclude or tag in derived:
            continue
        try:
            threshold = float(row["threshold"])
        except (TypeError, ValueError):
            continue
        if not 0 < threshold < 1:  # also rejects nan and inf
            continue
        domain = await domain_gate_tags(db, tag)
        if domain is None:
            undeclared.append(tag)
            continue
        derived[tag] = {"apply_mode": apply_mode_for(measured=True),
                        "operating_point": f"dedicated@{threshold!r}",
                        "gate_tags": list(domain)}
    return derived, undeclared



TRIAL_SOURCE_SCHEMA = "tagger-worker-trial-source/1"
_ENSURE_CHECKOUT = r"""
set -e
service="$1"; checkout="$2"; commit="$3"
ok() {
  [ "$(git -C "$checkout" rev-parse HEAD 2>/dev/null)" = "$commit" ] &&
    git -C "$checkout" diff --quiet HEAD 2>/dev/null
}
if ! ok; then
  # Missing, partial or modified: rebuild from scratch.
  git -C "$service" worktree remove --force "$checkout" 2>/dev/null || rm -rf "$checkout"
  git -C "$service" worktree prune
  git -C "$service" cat-file -e "$commit^{commit}" 2>/dev/null || git -C "$service" fetch -q origin
  mkdir -p "$(dirname "$checkout")"
  git -C "$service" worktree add -q --detach "$checkout" "$commit"
fi
touch "$checkout"
# Drop pinned checkouts nobody has dispatched to for two weeks; recreated on demand.
for old in "$(dirname "$checkout")"/*; do
  [ "$old" = "$checkout" ] && continue
  [ -n "$(find "$old" -maxdepth 0 -mtime +14 2>/dev/null)" ] || continue
  git -C "$service" worktree remove --force "$old" 2>/dev/null || rm -rf "$old"
done
git -C "$service" worktree prune
"""

def deployed_source(repo=REPO, mainline="origin/main"):
    """The commit this canonical checkout runs, and the tree digest a trial must reproduce."""
    import subprocess
    commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"],
                                     text=True, timeout=15).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise protocol.ProtocolError("deployed source commit invalid")
    # Only code every node can fetch: the shared checkout may sit on another
    # lane's unpushed branch, and a pin is permanent for its candidate.
    if subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, mainline],
                      timeout=15).returncode != 0:
        raise protocol.ProtocolError("deployed source is not on the published mainline")
    tree = subprocess.check_output(["git", "-C", str(repo), "ls-tree", "-r", commit], timeout=60)
    return commit, hashlib.sha256(tree).hexdigest()


def pinned_trial_source(directory, *, source=None):
    """Pin a candidate's trial source once: the deployed commit when it was first planned.

    Later deploys must not restart trials already in flight, so the pin is
    immutable; a new candidate (new lifecycle event) gets the then-deployed code.
    To re-pin one candidate deliberately (e.g. a parity fix landed after it was
    pinned), move its trial-source.json aside; its old receipts stay as evidence
    for the old plan identity and new trials run on the then-deployed code.
    """
    path = Path(directory) / "trial-source.json"
    if path.exists():
        return protocol.read_verified(path, TRIAL_SOURCE_SCHEMA)
    commit, digest = (source or deployed_source)()
    return protocol.write_once(path, {"schema": TRIAL_SOURCE_SCHEMA, "commit": commit,
                                      "source_sha256": digest})


def _auto_trial_checkout(worker, node, service_checkout, trial_dir, plan):
    """A clean detached worktree of the pinned commit, created on the node on demand.

    The caller still verifies it is clean and reproduces plan["source_sha256"].
    """
    path = trial_dir / "trial-source.json"
    if not path.exists():
        raise protocol.ProtocolError('trial_checkout "auto" needs trial settings with source "deployed"')
    source = protocol.read_verified(path, TRIAL_SOURCE_SCHEMA)
    if source["source_sha256"] != plan["source_sha256"]:
        raise protocol.ProtocolError("worker trial source pin mismatch")
    commit = source["commit"]
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise protocol.ProtocolError("worker trial source commit invalid")
    checkout = Path(node["home"]) / ".local/state/kura-tagger/trial-checkouts" / commit
    _worker_command(worker, ["sh", "-c", _ENSURE_CHECKOUT, "sh", str(service_checkout),
                             str(checkout), commit], timeout=300)
    return checkout
