#!/bin/bash
# scripts/lead_send.sh <agent> <text>
#
# The lead's send (#401, docs/notes/task-from-decision.md): before the text goes out, a decision in it becomes the
# receiving agent's tasks (scripts/task_decision.py send — an item naming an open #N is recorded on that task), and
# the text goes with 『[積んだ #N …]』 at its end, so the agent's own hook makes nothing twice. Anything wrong in the
# task step (no credentials, the API down) never stops the send: it goes without the trailer and says so here.
#
# How each agent is reached is the lead's own file, never this repository: ~/.config/kura/lead-send.json
#   {"<agent>": ["ssh", "<host>", "<the remote send command with {msg}>"], …}  — {msg} is replaced by the text,
#   shell-quoted when the command runs through ssh.
# The sender's credentials: ~/.config/kura/agent/<the rules' lead>.env (KURA_LEAD_ENV overrides).
set -uo pipefail
[ $# -eq 2 ] || { echo "usage: $0 <agent> <text>" >&2; exit 2; }
AGENT="$1"; TEXT="$2"
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
CONF="${KURA_LEAD_SEND:-$HOME/.config/kura/lead-send.json}"
LEAD=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["watch"]["lead"])' "$HERE/kura_task_rules.json") || exit 1
ENVF="${KURA_LEAD_ENV:-$HOME/.config/kura/agent/$LEAD.env}"
OUT=$(python3 "$HERE/task_decision.py" send --agent "$AGENT" --text "$TEXT" --env "$ENVF" 2>&1)
if TRAILER=$(printf '%s' "$OUT" | python3 -c 'import json,sys; print(json.loads(sys.stdin.read())["trailer"])' 2>/dev/null); then
  [ -n "$TRAILER" ] && TEXT="$TEXT $TRAILER" && echo "lead-send: $TRAILER" >&2
else
  echo "lead-send: the task step failed — sending without it: $(printf '%s' "$OUT" | tail -1)" >&2
fi
# kura #447: a send the receiver refuses (agent_blocked while its pane waits on a dialog) is kept and sent again
# (scripts/lead_send_queue.py; kura-lead-send-flush.timer every 5 minutes); older sends to the agent go first.
exec python3 "$HERE/lead_send_queue.py" send "$AGENT" "$TEXT"
