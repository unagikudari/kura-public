#!/bin/bash
# Description: a dev ComfyUI test window on trainer's GPU: the vision judge steps aside while the flag is up.
# Kind: CLI  (comfy_dev_yield.sh on [REASON] | off | status)
# Effects: on: checks the owner is idle and nothing ranked above the judge holds the GPU, raises
#          ~/.local/state/kura-tagger/comfy-dev-yield, stops trainer-vision-judge; off: lowers it, starts the judge.
#          Every raise / lower / refusal is a line in ~/.local/state/kura/comfy-dev-yield.log.
#
# kuralead 2026-12-02: the judge has the lowest GPU priority (LoRA training > Kura measurement > dev test > judge).
# Before this, a test stopped the judge's gate (its watcher) by hand; the gate (tagger/trainer_judge_gate.py) and the
# judge's ExecStartPre (trainer-judge-claim-gpu) now refuse to start it while the flag exists, so nothing has to be
# stopped but the judge itself, and the log is the record of when the window opened and closed.
# "Owner idle" = the live ComfyUI (127.0.0.1:8188) queue is empty and its last job not under output _test/ ended
# >= COMFY_DEV_IDLE_S (600) seconds ago.
set -u
STATE=${XDG_STATE_HOME:-$HOME/.local/state}
FLAG=${JUDGE_GATE_DEV_FLAG:-$STATE/kura-tagger/comfy-dev-yield}
LOG=$STATE/kura/comfy-dev-yield.log
Y=$STATE/kura-tagger
LIVE=${COMFY_LIVE_URL:-http://127.0.0.1:8188}
IDLE_S=${COMFY_DEV_IDLE_S:-600}
mkdir -p "$(dirname "$FLAG")" "$(dirname "$LOG")"
log() { echo "$(date '+%F %T') $*" >> "$LOG"; }

owner_idle() {
  python3 - "$LIVE" "$IDLE_S" <<'EOF'
import json, sys, time, urllib.request
live, idle = sys.argv[1], float(sys.argv[2])
q = json.load(urllib.request.urlopen(live + '/queue', timeout=10))
if q['queue_running'] or q['queue_pending']:
    sys.exit(1)
last = 0
for v in json.load(urllib.request.urlopen(live + '/history?max_items=64', timeout=10)).values():
    if '_test/' in json.dumps(v.get('prompt', ''), ensure_ascii=False):
        continue
    for m in v.get('status', {}).get('messages', []):
        if isinstance(m, list) and isinstance(m[1], dict):
            last = max(last, m[1].get('timestamp', 0))
sys.exit(0 if time.time() - last / 1000 >= idle else 1)
EOF
}

case "${1:-status}" in
  on)
    why="${2:-dev ComfyUI test}"
    if [ -e "$Y/lora-training-yield" ] || pgrep -f "lora-train/train-window.sh" >/dev/null; then
      log "refused ($why): a LoRA training holds the GPU"; echo "a LoRA training holds the GPU" >&2; exit 2; fi
    if [ -e "$Y/learning-yield" ]; then
      log "refused ($why): a Kura measurement job holds the GPU"; echo "a Kura measurement job holds the GPU" >&2; exit 2; fi
    if ! owner_idle; then
      log "refused ($why): the owner used ComfyUI in the last ${IDLE_S}s or its queue is not empty"; echo "owner not idle" >&2; exit 3; fi
    echo "$(date +%s) $why" > "$FLAG"
    systemctl --user stop trainer-vision-judge
    log "raised ($why); judge=$(systemctl --user is-active trainer-vision-judge)"
    ;;
  off)
    rm -f "$FLAG"
    systemctl --user start trainer-vision-judge || true
    log "lowered; judge=$(systemctl --user is-active trainer-vision-judge)"
    ;;
  status)
    [ -e "$FLAG" ] && echo "up since $(date -d @"$(cut -d' ' -f1 "$FLAG")" '+%F %T'): $(cut -d' ' -f2- "$FLAG")" || echo "down"
    ;;
  *) echo "usage: $0 on [REASON] | off | status" >&2; exit 64 ;;
esac
