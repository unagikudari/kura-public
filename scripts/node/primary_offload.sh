#!/bin/bash
# Move a home-relative directory to the external disk and leave a symlink (owner ruling 2026-11-24:
# 「すぐ使う予定のないものは全部外付けでいい」). Verifies with an rsync dry run before removing the original.
# In Git since 2026-12-05 (was ~/.local/state/primary-offload/offload.sh; owner: tools live in Git). Run by
# systemd/user/primary-offload-learning-jobs.service (tagger/deploy/nodes.json repo_units, primary).
set -euo pipefail
DEST=/mnt/hd-sgda/primary-offload-20261124
mountpoint -q /mnt/hd-sgda
exec 9>$HOME/.local/state/primary-offload/.lock; flock 9
for rel in "$@"; do
  src="$HOME/$rel"; dst="$DEST/$rel"
  [ -L "$src" ] && { echo "skip (already a link): $rel"; continue; }
  [ -d "$src" ] || { echo "skip (missing): $rel"; continue; }
  mkdir -p "$(dirname "$dst")"
  echo "$(date +%T) copy $rel ($(du -xsh "$src" | cut -f1))"
  rsync -aHAX "$src/" "$dst/"
  diff=$(rsync -aHAX --dry-run --itemize-changes "$src/" "$dst/" | head -5)
  [ -z "$diff" ] || { echo "VERIFY FAILED $rel: $diff"; exit 1; }
  [ "$(find "$src" -xdev | wc -l)" = "$(find "$dst" | wc -l)" ] || { echo "COUNT MISMATCH $rel"; exit 1; }
  mv "$src" "$src.offloading"
  ln -s "$dst" "$src"
  rm -rf "$src.offloading" 2>/dev/null || echo "leftover (needs root): $src.offloading"
  echo "$(date +%T) done $rel -> $dst ; free $(df -h --output=avail / | tail -1)"
done
