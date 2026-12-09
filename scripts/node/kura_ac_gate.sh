#!/bin/sh
# Effects: stops and starts this node's tagger workers by mains power (systemctl --user); writes nothing else.
# owner 2026-12-05 (via kuralead): the Steam Deck works for Kura only while on mains power — the moment it is unplugged
# the worker stops; back on power, it starts again. Declared per node in tagger/deploy/nodes.json "units".
#   kura_ac_gate.sh [unit ...]      (default kura-tagger@wd14.service)
# The worker unit also carries ExecCondition=kura_ac_gate.sh --check, so nothing else can start it on battery.
ac_online() {
    for p in /sys/class/power_supply/*; do
        [ "$(cat "$p/type" 2>/dev/null)" = Mains ] && [ "$(cat "$p/online" 2>/dev/null)" = 1 ] && return 0
    done
    return 1
}
if [ "${1:-}" = --check ]; then
    ac_online
    exit $?
fi
[ $# -gt 0 ] || set -- kura-tagger@wd14.service
was=unknown
while :; do
    if ac_online; then now=on; else now=off; fi
    if [ "$now" != "$was" ]; then
        if [ "$now" = off ]; then
            echo "mains power off: stopping $*"
            systemctl --user stop "$@"
        elif [ "$was" = off ]; then
            echo "mains power back: starting $*"
            systemctl --user start --no-block "$@"   # a oneshot (the comfy regression) would block the gate for hours
        fi
        was=$now
    fi
    sleep 2
done
