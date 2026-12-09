#!/usr/bin/env bash
# Run pytest against a disposable-cluster DSN slot (design:
# docs/notes/isolated-dsn-slot-design-20261210.md). The slot is a socket-only
# throwaway PostgreSQL (full_schema.cluster + load); the tests under it never
# reach the production database, and slot mode makes the conftest guard refuse
# production addresses even for live_db-marked tests.
#   scripts/test_slot.sh [--head|--baseline] <args for scripts/test_env.sh>
#   scripts/test_slot.sh --secret-boundary   # live secret-boundary check vs a head slot
# --head (default) loads baseline + every migration; --baseline loads the
# 0186 baseline only. Without this script, scripts/test_env.sh is unchanged.
set -euo pipefail
cd "$(dirname "$0")/.."
PY=$(bash scripts/test_env.sh --python)
exec "$PY" -m tests.isolated_dsn "$@"
