#!/usr/bin/env bash
# Build the web release of one core commit with the extension commits that commit pins, test it, and send it to the
# node that serves it (owner 2026-12-05 「一貫した仕組みであるべき」: this was kura-cc-web's hand-kept cc-web-build.sh).
#   scripts/web_release_build.sh <core commit> [--send <host>]
#
# Nothing of a build is kept (owner 2026-12-05 『残す用のものでなければ、はじめから tmp で作業する』): the worktree, the
# extension checkouts it pins, node_modules and the tarball all live in one directory under $KURA_WEB_BUILD_TMP (default
# /tmp, a tmpfs), made for this build and removed when it ends. Without --send the tarball is left in that directory
# (its path is printed) and the rest removed. With --send, kura-web.tar and its .sha256 go to
# <host>:/tmp/kura-web-transfer-<commit8>/, which scripts/web_release_switch.sh consumes and removes.
# The commit must be in $KURA_WEB_REPO (default ~/kura). The release origin is $KURA_WEB_ORIGIN.
set -euo pipefail
sha=${1:?usage: web_release_build.sh <core commit> [--send <host>]}
host=""
[ "${2:-}" = "--send" ] && host=${3:?--send needs a host}
origin=${KURA_WEB_ORIGIN:?set KURA_WEB_ORIGIN to the address the release is served at}
repo=${KURA_WEB_REPO:-$HOME/kura}
work=$(mktemp -d "${KURA_WEB_BUILD_TMP:-/tmp}/kura-web-build.XXXXXX")
wt=$work/core
keep_tar=""
cleanup() {
    for d in "$work"/ext-*; do [ -d "$d" ] && git -C "$d" worktree remove --force "$d" >/dev/null 2>&1 || true; done
    git -C "$repo" worktree remove --force "$wt" >/dev/null 2>&1 || true
    if [ -n "$keep_tar" ]; then find "$work" -mindepth 1 -maxdepth 1 ! -name 'kura-web.tar*' -exec rm -rf {} +
    else rm -rf "$work"; fi
    git -C "$repo" worktree prune >/dev/null 2>&1 || true
}
trap cleanup EXIT
git -C "$repo" worktree add -q --detach "$wt" "$sha"
cd "$wt"
test "$(git rev-parse HEAD)" = "$(git rev-parse "$sha^{commit}")"
test -z "$(git status --porcelain --untracked-files=no)"
exts=()
while read -r id commit url; do
    src=${KURA_EXT_REPOS:-$HOME}/$(basename "$url" .git)
    git -C "$src" cat-file -e "$commit^{commit}" 2>/dev/null || git -C "$src" fetch -q origin "$commit"
    git -C "$src" worktree add -q --detach "$work/ext-$id" "$commit"
    test "$(git -C "$work/ext-$id" rev-parse HEAD)" = "$commit"
    exts+=(--extension "$work/ext-$id")
done < <(python3 -c 'import json;[print(k,v["commit"],v["repository"]) for k,v in json.load(open("release/extension_sources.json"))["extensions"].items()]')
python3 scripts/compose_extensions.py --runtime "$PWD" "${exts[@]}" --check >/dev/null
python3 scripts/compose_extensions.py --runtime "$PWD" "${exts[@]}" | tail -1
test -z "$(git status --porcelain --untracked-files=no)"
node=${KURA_NODE:-$(command -v node || ls -d "$HOME"/.nvm/versions/node/v24.*/bin/node | sort -V | tail -1)}
export PATH="$(dirname "$node"):$HOME/.local/bin:$PATH"
export CHROMIUM=${CHROMIUM:-$(ls -d "$HOME"/.cache/ms-playwright/chromium-*/chrome-linux*/chrome 2>/dev/null | sort -V | tail -1)}
cd web
npm ci --no-audit --no-fund >"$work/npm-ci.log" 2>&1 || { tail -20 "$work/npm-ci.log" >&2; exit 1; }
ORIGIN="$origin" npm run build >"$work/build.log" 2>&1 || { tail -30 "$work/build.log" >&2; exit 1; }
grep -E '"(version|commit|dirty)"' src/lib/build_info.ts
timeout 500 uv run -q --with playwright==1.57.0 python tests/extension-navigation.browser.py >"$work/browser.log" 2>&1 || true
tail -1 "$work/browser.log" | grep -q '"status": "PASS"' || { tail -30 "$work/browser.log" >&2; exit 1; }
cat build/client/_app/version.json; echo
tar -cf "$work/kura-web.tar" build src/lib/build_info.ts
cd "$work"
sha256sum kura-web.tar > kura-web.tar.sha256
cat kura-web.tar.sha256
if [ -n "$host" ]; then
    short=$(git -C "$wt" rev-parse --short=8 HEAD)
    dest=/tmp/kura-web-transfer-$short
    ssh "$host" mkdir -p "$dest"
    scp -q kura-web.tar kura-web.tar.sha256 "$host:$dest/"
    echo "sent to $host:$dest"
else
    keep_tar=1
    echo "tarball: $work/kura-web.tar (in /tmp; the rest of the build is removed)"
fi
