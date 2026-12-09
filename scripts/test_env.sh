#!/usr/bin/env bash
# The one way to make and use Kura's test environment (owner 2026-12-05 「一貫した仕組みであるべき」, via kuralead).
#   scripts/test_env.sh tests/test_x.py -q        run pytest in it (made or remade first when needed)
#   scripts/test_env.sh --python                  print its python, for other tools
# Python 3.14 and api/requirements.lock, as the API runs on primary, then the exact test-only pins of
# tests/requirements-test.txt; the lock is applied again last, so no test package can move an API dependency. The venv is
# remade whenever either file changes (a stamp of both). It lives outside the checkout ($KURA_TEST_VENV, default
# ~/.cache/kura-test-venv) and never in the API's own venv.
# Not this: `uv run --with-requirements api/requirements.txt` (ranges, not pins) — on 2026-12-05 it brought a newer
# opentelemetry than the API's and 30 tests failed in fastapi's telemetry (get_logger TypeError) that pass here.
set -euo pipefail
cd "$(dirname "$0")/.."
venv=${KURA_TEST_VENV:-$HOME/.cache/kura-test-venv}
uv=$(command -v uv || echo "$HOME/.local/bin/uv")
stamp=$(cat api/requirements.lock tests/requirements-test.txt | sha256sum | cut -c1-16)
if [ ! -f "$venv/.kura-test-env-$stamp" ]; then
    "$uv" venv -q --clear --python 3.14 "$venv"
    "$uv" pip install -q --python "$venv/bin/python" --require-hashes -r api/requirements.lock
    "$uv" pip install -q --python "$venv/bin/python" -r tests/requirements-test.txt
    "$uv" pip install -q --python "$venv/bin/python" --require-hashes -r api/requirements.lock
    "$uv" pip check -q --python "$venv/bin/python"
    touch "$venv/.kura-test-env-$stamp"
fi
if [ "${1:-}" = "--python" ]; then
    echo "$venv/bin/python"
    exit 0
fi
# Test files never go to /tmp (kuralead 2026-12-05: one Kura run left 248k inodes in trainer's /tmp/pytest-of-desk and
# filled the tmpfs to 100%). Each run gets its own basetemp and TMPDIR under $KURA_TEST_TMP (default ~/.cache/kura-test-tmp),
# removed when the run ends; a --basetemp given by the caller is kept as given (and not removed).
for arg in "$@"; do
    case "$arg" in --basetemp|--basetemp=*) exec "$venv/bin/python" -m pytest -p no:cacheprovider "$@";; esac
done
root=${KURA_TEST_TMP:-$HOME/.cache/kura-test-tmp}
run=$(mkdir -p "$root" && mktemp -d "$root/run-XXXXXX")
# A git a test started can still be writing objects when pytest returns (kura-cc-web 2026-12-05: 9 inodes left under
# objects/pack): a second pass after a pause removes what the first raced with.
trap 'rm -rf "$run" 2>/dev/null || { sleep 2; rm -rf "$run"; }' EXIT
mkdir -p "$run/tmp"
TMPDIR="$run/tmp" "$venv/bin/python" -m pytest -p no:cacheprovider --basetemp="$run/tmp/pytest" "$@"
