#!/usr/bin/env bash
# On the serving node: switch the web to the release web_release_build.sh sent for <commit8> (owner 2026-12-05
# 「一貫した仕組みであるべき」: this was typed by hand). Checks the tarball's sha256, unpacks it into a worktree of ~/kura at
# that commit, installs the private probe env (web/.env.server, 0600) only for the switch, then runs
# web/scripts/web-release.py (warm, then switch the ingress), which copies the build into
# ~/.local/share/kura-web/releases/<name> — the only thing a release runs from.
#   scripts/web_release_switch.sh <commit8>
#
# Work in /tmp, keep only the release (owner 2026-12-05 『残す用のものでなければ、はじめから tmp で作業する』): the transfer
# (/tmp/kura-web-transfer-<commit8>, from web_release_build.sh --send) and the source worktree (/tmp/kura-web-release-
# <commit8>) are removed when the switch ends, whether it worked or not. As insurance, releases nobody can return to are
# pruned after a switch: kept are the active and previous ones, the $KURA_WEB_KEEP newest activated ones (default 5 —
# a new release copies its assets from the 3 newest), anything younger than a day, and any whose unit is running.
set -euo pipefail
short=${1:?usage: web_release_switch.sh <commit8>}
origin=${KURA_WEB_ORIGIN:?set KURA_WEB_ORIGIN to the address the release is served at}
runtime=${KURA_RUNTIME:-$HOME/kura}
tmp=${KURA_WEB_SWITCH_TMP:-/tmp}
release=$tmp/kura-web-release-$short
transfer=$tmp/kura-web-transfer-$short
[ -d "$transfer" ] || transfer=$HOME/kura-web-transfer-$short      # a transfer sent by an older build script
node=${KURA_NODE:-$(command -v node || ls -d "$HOME"/.nvm/versions/node/v24.*/bin/node | sort -V | tail -1)}
cleanup() {
    rm -f "$release/web/.env.server"
    git -C "$runtime" worktree remove --force "$release" >/dev/null 2>&1 || rm -rf "$release"
    git -C "$runtime" worktree prune >/dev/null 2>&1 || true
    rm -rf "$transfer"
}
trap cleanup EXIT
git -C "$runtime" worktree add -q --detach "$release" "$short"
(cd "$transfer" && sha256sum -c kura-web.tar.sha256)
tar -xf "$transfer/kura-web.tar" -C "$release/web"
install -m600 "$runtime/web/.env.server" "$release/web/.env.server"
python3 "$runtime/web/scripts/web-release.py" --source "$release" --origin "$origin" --node "$node" | tail -1
python3 "$runtime/scripts/web_release_prune.py" --keep "${KURA_WEB_KEEP:-5}" | tail -1
