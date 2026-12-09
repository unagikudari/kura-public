#!/usr/bin/env python3
"""Write primary's GPU state to ~/.local/state/kura-gpu/<host>.json every tick (kuralead with kawalead, 2026-11-30).

Owner: "wait for primary to be free". Review's agent-vlm (llama.cpp Vulkan) reads this file, wakes only after ComfyUI has
been idle for 5 minutes, and yields as soon as `comfy_busy` is set. It does not use gpu_busy_percent (it reads
0-100 in bursts on this APU and says nothing about who holds memory); these are the facts it uses instead:

  comfy        ComfyUI's /queue: running and pending prompts; `comfy_busy`; `comfy_idle_since` (carried across ticks:
               the first tick ComfyUI was seen idle, or null while busy). ComfyUI down counts as idle (`up` false).
  tagger       each kura-tagger@ unit: active or not, the device it declares (KURA_TAGGER_DEVICE), and whether one
               of its processes holds the GPU (is a KFD process).
  memory       VRAM and GTT used/total from sysfs (mem_info_*).
  kfd          the processes holding the GPU through KFD (ROCm: ComfyUI, the tagger, training): pid, command, unit.
  render       the processes with a DRM render node open (Vulkan, e.g. llama.cpp, does not go through KFD; only
               this user's processes are visible).
  learning     the LoRA training flag file (KURA_GPU_STATE_LEARNING_FLAG) and the kura-learning-* units running.
  amdgpu_errors  GPU failures in the last hour, by source (kuralead/kawalead 2026-11-30: Vulkan's ErrorDeviceLost is
               raised in userspace, so the kernel alone misses the 11-23 kind):
                 kernel    kernel messages naming amdgpu at priority err or worse (warnings are only workqueue notes)
                 agent-vlm its journal (llama.cpp Vulkan)        } lines matching GPU_FAILURE: DeviceLost
                 comfy     the logs of the ComfyUI-image          } (vk::DeviceLostError, ErrorDeviceLost),
                           containers (ComfyUI, Wan, lora-train)  } VK_ERROR_DEVICE_LOST, hipErrorLaunchFailure,
                 tagger    kura-tagger@wd14's journal (ROCm)      } HSA_STATUS_ERROR, GPU hang/reset, fatal ggml_vulkan
               count is the total and last the newest line overall; count is null when any source cannot be read.
  agent_vlm    whether agent-vlm is paused (its flag file) and what the guard below did this tick.
  updated_at   ISO time of this tick; a reader treats a file older than ~2 minutes as unknown.

The guard (kuralead 2026-11-30, with kawalead): the remaining danger is the moment the owner starts ComfyUI while
agent-vlm holds the APU (the 11-23 Vulkan ErrorDeviceLost). When the last hour has any amdgpu error — or the journal
cannot be read — and agent-vlm is not paused, it puts the pause flag back, stops agent-vlm, and tells kuralead and
kawalead once. It errs on the side of the owner's generations. It never removes the flag or starts anything.
The file is replaced atomically."""
import datetime
import json
import os
import re
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

HOME = Path.home()
OUT = Path(os.environ.get("KURA_GPU_STATE_DIR") or HOME / ".local/state/kura-gpu")
COMFY = os.environ.get("KURA_GPU_STATE_COMFYUI", "http://127.0.0.1:8188")
VLM_FLAG = Path(os.environ.get("KURA_GPU_STATE_VLM_FLAG") or HOME / ".local/state/agent-vlm.paused")
VLM_UNIT = os.environ.get("KURA_GPU_STATE_VLM_UNIT", "agent-vlm.service")
ERROR_WINDOW = "-1h"
GPU_FAILURE = re.compile(r"DeviceLost|VK_ERROR_DEVICE_LOST|hipErrorLaunchFailure|HSA_STATUS_ERROR|GPU (hang|reset)"
                         r"|ggml_vulkan.*(fatal|abort|lost)", re.I)
USER_UNITS = {"agent-vlm": VLM_UNIT,
              "tagger": "kura-tagger@wd14.service"}
COMFY_IMAGE = os.environ.get("KURA_GPU_STATE_COMFY_IMAGE", "comfyui-gfx1151")
LEARNING_FLAG = Path(os.environ.get("KURA_GPU_STATE_LEARNING_FLAG")
                     or HOME / ".local/state/kura-tagger/lora-training-yield")
DRM = Path(os.environ.get("KURA_GPU_STATE_DRM") or "/sys/class/drm")
KFD = Path(os.environ.get("KURA_GPU_STATE_KFD") or "/sys/class/kfd/kfd/proc")
PROC = Path("/proc")
# Declared, time-limited known incidents (kuralead 2026-12-05: the 02:50 LoRA-trial reset kept the judge paused for an
# hour after recovery). Each entry: {"from", "until", "expires", "reason", "by"} as ISO times with offset. Journal lines
# stamped inside [from, until] are not counted while now < expires; anything else still counts. An entry missing a
# field, or an unreadable file, is ignored (counts as no declaration — the guard stays strict).
KNOWN = Path(os.environ.get("KURA_GPU_STATE_KNOWN") or HOME / ".local/state/kura-gpu/known-incidents.json")


def now():
    return datetime.datetime.now(datetime.timezone.utc).astimezone()


def comfy_queue(url, opener=urllib.request.urlopen):
    try:
        with opener(url.rstrip("/") + "/queue", timeout=3) as response:
            doc = json.load(response)
        return {"up": True, "running": len(doc.get("queue_running") or []),
                "pending": len(doc.get("queue_pending") or [])}
    except Exception:  # noqa: BLE001 -- ComfyUI down (its container stopped): nothing is generating
        return {"up": False, "running": 0, "pending": 0}


def read_int(path):
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def memory(drm=DRM):
    cards = []
    for card in sorted(drm.glob("card[0-9]*")):
        dev = card / "device"
        if not (dev / "mem_info_vram_used").exists() or "-" in card.name:
            continue
        cards.append({"card": card.name, **{k: read_int(dev / f"mem_info_{k}") for k in
                                            ("vram_used", "vram_total", "gtt_used", "gtt_total")}})
    return cards


def unit_of(pid, proc=PROC):
    try:
        for line in (proc / str(pid) / "cgroup").read_text().splitlines():
            for part in reversed(line.split("/")):
                if part.endswith((".service", ".scope")):
                    return part
    except OSError:
        pass
    return None


def kfd_processes(kfd=KFD, proc=PROC):
    out = []
    try:
        pids = sorted(int(p.name) for p in kfd.iterdir() if p.name.isdigit())
    except OSError:
        return out
    for pid in pids:
        try:
            command = (proc / str(pid) / "comm").read_text().strip()
        except OSError:
            continue  # exited between the listing and the read
        out.append({"pid": pid, "command": command, "unit": unit_of(pid, proc)})
    return out


def render_clients(proc=PROC):
    out = []
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fds = list((entry / "fd").iterdir())
            if not any(os.readlink(fd).startswith("/dev/dri/renderD") for fd in fds):
                continue
            command = (entry / "comm").read_text().strip()
        except OSError:
            continue  # another user's process, or it exited
        out.append({"pid": int(entry.name), "command": command, "unit": unit_of(int(entry.name), proc)})
    return sorted(out, key=lambda p: p["pid"])


def systemctl(*args):
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def taggers(kfd_units):
    out = []
    for line in systemctl("list-units", "--all", "--plain", "--no-legend", "kura-tagger@*.service").splitlines():
        unit = line.split()[0] if line.split() else ""
        if not unit.startswith("kura-tagger@"):
            continue
        shown = dict(l.split("=", 1) for l in systemctl("show", unit, "-p", "ActiveState", "-p", "Environment")
                     .splitlines() if "=" in l)
        env = dict(e.split("=", 1) for e in shown.get("Environment", "").split() if "=" in e)
        out.append({"unit": unit, "active": shown.get("ActiveState") == "active",
                    "device": env.get("KURA_TAGGER_DEVICE", "cpu"), "holds_gpu": unit in kfd_units})
    return out


def learning():
    units = [l.split()[0] for l in systemctl("list-units", "--state=active", "--plain", "--no-legend",
                                              "kura-learning-*.service").splitlines() if l.split()]
    return {"flag": LEARNING_FLAG.exists(), "flag_path": str(LEARNING_FLAG), "units": units}


def _lines(argv, run):
    """stdout lines of a reader, or None and why when it cannot be read."""
    try:
        out = run(argv, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, str(exc)[:200]
    if out.returncode != 0:
        return None, (out.stderr or f"{argv[0]} failed").strip()[:200]
    return (out.stdout or "").splitlines() + (out.stderr or "").splitlines(), None


def known_windows(path=KNOWN, at=None):
    """[(from, until)] of the declarations still in force."""
    at = at or now()
    try:
        entries = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    out = []
    for e in entries if isinstance(entries, list) else []:
        try:
            if not (str(e["reason"]).strip() and str(e["by"]).strip()):
                continue
            start, end, expires = (datetime.datetime.fromisoformat(e[k]) for k in ("from", "until", "expires"))
        except (KeyError, TypeError, ValueError):
            continue
        if at < expires:
            out.append((start, end))
    return out


def _stamp(line):
    try:
        return datetime.datetime.fromisoformat(line.split(" ", 1)[0])
    except ValueError:
        return None


def _source(lines, why, match, known=()):
    if lines is None:
        return {"count": None, "last": None, "error": why}
    hits, excused = [], 0
    for l in lines:
        if not match(l):
            continue
        t = _stamp(l) if known else None
        if t is not None and t.tzinfo is not None and any(a <= t <= b for a, b in known):
            excused += 1
            continue
        hits.append(l)
    return {"count": len(hits), "last": hits[-1][:500] if hits else None, **({"known": excused} if excused else {})}


def amdgpu_errors(run=subprocess.run, known=None):
    known = known_windows() if known is None else known
    sources = {}
    lines, why = _lines(["journalctl", "-k", "-p", "err", "--since", ERROR_WINDOW, "--no-pager", "-o", "short-iso"], run)
    sources["kernel"] = _source(lines, why, lambda l: "amdgpu" in l.lower(), known)
    for name, unit in USER_UNITS.items():
        lines, why = _lines(["journalctl", "--user", "-u", unit, "--since", ERROR_WINDOW, "--no-pager",
                             "-o", "short-iso"], run)
        sources[name] = _source(lines, why, GPU_FAILURE.search, known)
    listing, why = _lines(["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}"], run)
    if listing is None:
        sources["comfy"] = {"count": None, "last": None, "error": why}
    else:
        hits, errors = [], []
        for row in listing:
            name, _, image = row.partition("\t")
            if not image.startswith(COMFY_IMAGE):
                continue
            lines, why = _lines(["docker", "logs", "--since", "1h", name], run)
            if lines is None:
                errors.append(f"{name}: {why}")
                continue
            hits += [f"{name}: {l}" for l in lines if GPU_FAILURE.search(l)]
        sources["comfy"] = ({"count": None, "last": hits[-1][:500] if hits else None, "error": "; ".join(errors)[:300]}
                            if errors else {"count": len(hits), "last": hits[-1][:500] if hits else None})
    counts = [v["count"] for v in sources.values()]
    lasts = [f"{k}: {v['last']}" for k, v in sources.items() if v.get("last")]
    unreadable = {k: v["error"] for k, v in sources.items() if v["count"] is None}
    return {"window": "1h", "count": None if unreadable else sum(counts), "last": lasts[-1] if lasts else None,
            "sources": sources, **({"error": "; ".join(f"{k}: {v}" for k, v in unreadable.items())[:300]}
                                   if unreadable else {})}


def notify(text, run=subprocess.run):
    """Best effort, once per pause: kuralead (nodeb) and kawalead (trainer). Returns who was reached."""
    targets = {
        "kuralead": ["herdr", "--machine", "nodeb", "agent", "prompt", "w1:p1", text],
        "kawalead": ["ssh", "-o", "ConnectTimeout=10", "trainer",
                     "export XDG_RUNTIME_DIR=/run/user/$(id -u) PATH=$HOME/.local/bin:$PATH; "
                     "herdr --session codex-root agent prompt kawalead " + json.dumps(text)],
    }
    reached = {}
    for who, argv in targets.items():
        try:
            reached[who] = run(argv, capture_output=True, text=True, timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            reached[who] = False
    return reached


def guard(errors, *, flag=VLM_FLAG, unit=VLM_UNIT, at=None, stop=None, tell=notify):
    """Pause agent-vlm when the last hour has an amdgpu error (or nothing can be said about it). Acts only on the
    transition from running to paused, so a pause is announced once; it never unpauses."""
    paused = flag.exists()
    if paused or errors.get("count") == 0:
        return {"paused": paused, "action": None}
    at = at or now()
    by = ", ".join(f"{k} {v['count']}" for k, v in (errors.get("sources") or {}).items() if v.get("count"))
    why = (f"GPU errors in the last hour: {errors['count']}" + (f" ({by})" if by else "")
           if errors.get("count") is not None else f"a GPU log is unreadable: {errors.get('error')}")
    flag.parent.mkdir(parents=True, exist_ok=True)
    flag.write_text(f"paused by kura-gpu-state at {at.isoformat(timespec='seconds')}: {why}\n"
                    f"last: {errors.get('last')}\nremove this file to allow agent-vlm again\n")
    stopped = (stop or (lambda u: subprocess.run(["systemctl", "--user", "stop", u], capture_output=True,
                                                   timeout=60).returncode == 0))(unit)
    told = tell(f"kura-gpu-state (primary): agent-vlm を止めた — {why}。最後の行: {errors.get('last')}。"
                f"owner の ComfyUI を守るため flag {flag} を戻した (外すまで起きない)。")
    return {"paused": True, "action": {"at": at.isoformat(timespec="seconds"), "why": why, "stopped": stopped,
                                       "told": told}}


def state(previous, *, at=None, comfy=None, kfd=None, mem=None, tagger=None, learn=None, render=None, errors=None,
          vlm=None):
    at = at or now()
    comfy = comfy if comfy is not None else comfy_queue(COMFY)
    busy = comfy["running"] + comfy["pending"] > 0
    idle_since = None if busy else ((previous or {}).get("comfy_idle_since") or at.isoformat(timespec="seconds"))
    kfd = kfd if kfd is not None else kfd_processes()
    return {"schema": "kura-gpu-state/1", "host": socket.gethostname(),
            "updated_at": at.isoformat(timespec="seconds"),
            "comfy": comfy, "comfy_busy": busy, "comfy_idle_since": idle_since,
            "tagger": tagger if tagger is not None else taggers({p["unit"] for p in kfd}),
            "memory": mem if mem is not None else memory(),
            "kfd": kfd,
            "render": render if render is not None else render_clients(),
            "learning": learn if learn is not None else learning(),
            "amdgpu_errors": errors if errors is not None else amdgpu_errors(),
            "agent_vlm": vlm}


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
    os.replace(tmp, path)


def main():
    path = OUT / f"{socket.gethostname()}.json"
    try:
        previous = json.loads(path.read_text())
    except (OSError, ValueError):
        previous = None
    doc = state(previous)
    act = guard(doc["amdgpu_errors"], at=datetime.datetime.fromisoformat(doc["updated_at"]))
    last = (previous or {}).get("agent_vlm") or {}
    doc["agent_vlm"] = {"paused": act["paused"], "flag": str(VLM_FLAG),
                        "last_action": act["action"] or last.get("last_action")}
    write(path, doc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
