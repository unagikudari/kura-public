#!/bin/sh
# trainer-vision-judge ExecStartPre (installed as ~/.local/bin/trainer-judge-claim-gpu, a symlink to this file).
# kura-cc-tagger 2026-11-30 (kuralead): before the judge loads, the Kura tagger worker leaves the GPU.
# 2026-12-03 (kuralead, after the judge failed to load every ~7 min with the GPU idle):
#   - a LoRA training is read from its flag or a live pid file only (pgrep -f matched itself);
#   - the live ComfyUI (:8188) is asked to unload its models and free VRAM first — only when its queue is empty;
#     a busy queue refuses the start (the owner's work comes first), like the tagger's ExecStartPre;
#   - the yield flag is raised only once every check passed, so a refused start leaves no flag behind.
STATE=$HOME/.local/state/kura-tagger
TRAINING=$STATE/lora-training-yield
TRAINING_PID=$STATE/lora-training.pid
LEARNING=$STATE/learning-yield   # 2026-12-01 (kuralead): a Kura measurement job comes before the judge
DEV=$STATE/comfy-dev-yield       # 2026-12-02 (kuralead): a dev ComfyUI test window (~/kura/tagger/comfy_dev_yield.sh)
COMFY=${JUDGE_COMFY_URL:-http://127.0.0.1:8188}
FLAG=$STATE/judge-yield
refuse() { echo "$1: the judge does not start (the request is refused; ask again later)" >&2; exit 1; }
[ -e "$DEV" ] && refuse "a dev ComfyUI test window holds the GPU"
[ -e "$LEARNING" ] && refuse "a Kura learning job holds the GPU"
[ -e "$TRAINING" ] && refuse "a LoRA training window holds the GPU"
if [ -s "$TRAINING_PID" ] && kill -0 "$(cat "$TRAINING_PID")" 2>/dev/null; then refuse "a LoRA training (pid file) holds the GPU"; fi
q=$(curl -sf --max-time 10 "$COMFY/queue" 2>/dev/null)
if [ -n "$q" ]; then
  busy=$(printf '%s' "$q" | python3 -c 'import json,sys; q=json.load(sys.stdin); print(1 if q.get("queue_running") or q.get("queue_pending") else 0)' 2>/dev/null)
  [ "$busy" = 1 ] && refuse "ComfyUI is working (its queue is not empty)"
  curl -sf --max-time 30 -X POST -H 'Content-Type: application/json' -d '{"unload_models": true, "free_memory": true}' "$COMFY/free" >/dev/null 2>&1 || true
fi
mkdir -p "$STATE"; touch "$FLAG"
for i in $(seq 90); do
  pid=$(systemctl --user show kura-tagger@wd14 -p MainPID --value 2>/dev/null)
  if [ -z "$pid" ] || [ "$pid" = 0 ] || ! nvidia-smi --query-compute-apps=pid --format=csv,noheader | grep -qx "$pid"; then exit 0; fi
  sleep 1
done
echo "tagger still on the GPU after 90 s" >&2; exit 0
