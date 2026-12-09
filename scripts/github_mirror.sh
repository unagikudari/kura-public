#!/bin/bash
# Description: mirror gitlab's main and release tags to GitHub from primary, the same commits only
# Kind: oneshot (timer kura-github-mirror.timer, every 10 min on primary)
# Effects: git push to the "github" remote (main and v* tags); no hook (the gate ran on the gitlab push)
# Requires: remotes "origin" (gitlab, the one place primary pushes) and "github"
# Runs-on: primary
# kuralead 2026-11-29: the deploy source is primary's main alone; GitHub is a mirror, never a source.
# Fast-forward only: a GitHub main that is not an ancestor of gitlab's is reported, never forced.
set -uo pipefail
REPO="${KURA_REPO:-$HOME/kura}"
cd "$REPO" || exit 1
timeout 120 git fetch --quiet origin "refs/heads/main:refs/remotes/origin/main" || { echo "github-mirror: gitlab fetch failed" >&2; exit 1; }
want="$(git rev-parse --verify --quiet refs/remotes/origin/main)" || exit 1
have="$(timeout 60 git ls-remote github refs/heads/main | cut -f1)" || { echo "github-mirror: GitHub unreachable" >&2; exit 1; }
if [ "$have" = "$want" ]; then
  exit 0
fi
if [ -n "$have" ] && ! git merge-base --is-ancestor "$have" "$want" 2>/dev/null; then
  echo "github-mirror: GitHub main $have is not an ancestor of gitlab main $want — not forced" >&2
  exit 1
fi
timeout 300 git push --quiet --no-verify github "$want:refs/heads/main" || { echo "github-mirror: push failed" >&2; exit 1; }
tags="$(git tag --merged "$want" --list 'v*' | sort -V | tail -50)"
[ -n "$tags" ] && timeout 300 git push --quiet --no-verify github $(printf 'refs/tags/%s ' $tags) 2>/dev/null
now="$(timeout 60 git ls-remote github refs/heads/main | cut -f1)"
[ "$now" = "$want" ] && echo "github-mirror: GitHub main = $want" || { echo "github-mirror: GitHub main $now after push, wanted $want" >&2; exit 1; }
