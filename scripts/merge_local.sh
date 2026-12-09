#!/bin/bash
# scripts/merge_local.sh [--reload] <branch> <minor|patch> <description>
#
# Merge a branch into main, version it, tag it and push — all in a dedicated worktree, never in ~/kura.
# kuralead 2026-12-04: ~/kura is the production checkout kura-api's reload reads; a merge left half-done there
# (5c881226) was served by half the workers. kuralead 2026-12-05: a commit procedure that went wrong twice moves
# into one shared tool (#109: a ';' let the merge step run with no commit and left a wrong local tag).
#
#   - one run at a time (flock): the worktree is shared by every lane on this machine
#   - every step chained: any failure stops the run; the trap aborts the merge, deletes the local tag and puts the
#     worktree back on origin/main. ~/kura is never touched unless the push succeeded
#   - the version is main's next minor/patch, skipping a tag another lane already holds; VERSION/CHANGELOG
#     conflicts are rewritten, any other conflict stops the run
#   - refused: a branch with nothing to merge, a merge that changes nothing but VERSION/CHANGELOG, and one that
#     brings in a composed extension file (listed in .kura-extensions.json — those come from the pins)
#   - the CHANGELOG entry is every line the branch added to CHANGELOG.md (else every commit subject), so a
#     branch of several commits keeps all of them (kura-cc-web review 2026-12-05)
#   - main and the tag go up in one atomic push; then ~/kura fast-forwards (only on main, never rewritten) and
#     its extensions are synced to the new pins
#   - --reload: then python3 scripts/kura_api_reload.py in ~/kura (rolling, never a restart). Without it the run
#     ends by saying so when ~/kura has that script, so a caller on primary does not forget the deploy step
#
#   - refused: a branch whose commit says `Merge-Requires: <id>` until release/merge_checks.json's <id> (from main)
#     passes, and one whose CHANGELOG asks for an outside step in words without such a trailer (#235)
#   - refused: a checkout whose origin is not the canonical remote (gitlab) — GitHub is a mirror, never a source;
#     it prints how to hand the branch to primary (a ref only) and run the merge there
#
#   - #392 (the lead 12-06: eight lanes' merges waited on this lock at once and the eighth gave up after 30 minutes):
#     a lane's call goes into the merge queue (scripts/merge_queue.py submit) and waits there for its turn; the
#     queue's one runner calls this in stage mode (KURA_MERGE_STAGE=1): no lock (the runner holds it), the merge goes
#     on top of the worktree's HEAD (the batch so far), its commit and tag are made and nothing is pushed — the runner
#     tests the batch once and pushes it (docs/notes/merge-queue.md). KURA_MERGE_DIRECT=1 runs alone as before (tests).
#
# KURA_MERGE_REPO (default ~/kura) and KURA_MERGE_WORKTREE (default $XDG_RUNTIME_DIR/kura-wt/merge) are for tests.
set -euo pipefail
RELOAD=0
if [ "${1:-}" = --reload ]; then RELOAD=1; shift; fi
[ $# -eq 3 ] || { echo "usage: $0 [--reload] <branch> <minor|patch> <description>" >&2; exit 2; }
BR="$1"; KIND="$2"; DESC="$3"
case "$KIND" in minor|patch) ;; *) echo "merge-local: kind must be minor or patch" >&2; exit 2;; esac
REPO="${KURA_MERGE_REPO:-$HOME/kura}"
# kuralead 2026-12-05 (version_collision): main is published to the canonical remote only. nodeb's ~/kura had origin =
# GitHub (the mirror), so two merges went to GitHub alone and 1.483.1 existed twice with different contents.
# A checkout whose origin is not the canonical one publishes nothing: it hands the branch to the merge host (primary) as
# a ref only — primary's working tree and its checked-out main are untouched (git refuses a push to the current branch) —
# and the merge runs there (kuralead 12-05: no new keys; nodeb makes branches, primary merges). Never through GitHub.
# KURA_MERGE_CANONICAL and KURA_MERGE_HOST are for tests.
CANON="${KURA_MERGE_CANONICAL:-git@gitlab.com:unagikudari/kura.git}"
MERGE_HOST="${KURA_MERGE_HOST:-primary}"
ORIGIN="$(git -C "$REPO" remote get-url origin 2>/dev/null || true)"
[ "$ORIGIN" = "$CANON" ] || {
  R=""; [ "$RELOAD" = 1 ] && R="--reload "
  echo "merge-local: this checkout does not publish (origin is '$ORIGIN', not the canonical $CANON)." >&2
  echo "  Merge on $MERGE_HOST instead — hand it the branch (a ref only), then run merge_local there:" >&2
  echo "    git -C $REPO push $MERGE_HOST:kura $BR:refs/heads/$BR" >&2
  echo "    ssh $MERGE_HOST $(printf '%q' "bash ~/kura/scripts/merge_local.sh $R$BR $KIND $(printf '%q' "$DESC")")" >&2
  exit 2
}
# owner 2026-12-05: what is not kept is made in a temporary place from the start — the worktree lives in the
# user's runtime directory (tmpfs, gone on reboot; recreated from origin/main on the next run).
# #346 (12-06): one queue for every caller. A run over ssh often has no XDG_RUNTIME_DIR, and fell back to /tmp — its own
# lock (/tmp/kura-wt/.merge-local.lock, 12:17), so a merge landed on main while another run's test gate was running, and
# its kept results went where nothing reads them. The base is the user's runtime directory, named from the uid if unset.
[ -n "${XDG_RUNTIME_DIR:-}" ] || { [ -d "/run/user/$(id -u)" ] && XDG_RUNTIME_DIR="/run/user/$(id -u)" && export XDG_RUNTIME_DIR; }
STAGE="${KURA_MERGE_STAGE:-0}"
if [ "$STAGE" != 1 ] && [ "${KURA_MERGE_DIRECT:-0}" != 1 ]; then
  R=(); [ "$RELOAD" = 1 ] && R=(--reload)
  exec python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/merge_queue.py" submit "${R[@]}" "$BR" "$KIND" "$DESC"
fi
WT="${KURA_MERGE_WORKTREE:-${XDG_RUNTIME_DIR:-/tmp}/kura-wt/merge}"
mkdir -p "$(dirname "$WT")"
if [ "$STAGE" != 1 ]; then
  exec 9>"$(dirname "$WT")/.merge-local.lock"
  flock -w 1800 9 || { echo "merge-local: another merge is running (lock held 30 min)" >&2; exit 1; }   # #303: the suite runs inside
fi

PUSHED=0
NEW=""
cleanup() {
  rc=$?
  if [ $rc -ne 0 ]; then
    git -C "$WT" merge --abort >/dev/null 2>&1 || true
    if [ -n "$NEW" ] && [ "$PUSHED" = 0 ]; then git -C "$WT" tag -d "v$NEW" >/dev/null 2>&1 || true; fi
    git -C "$WT" reset -q --hard "${START:-origin/main}" >/dev/null 2>&1 || true   # stage: back to the batch so far
    if [ "$PUSHED" = 1 ]; then
      echo "merge-local: stopped (rc=$rc) AFTER the push — main and v$NEW are on origin; check origin/main and $REPO" >&2
    else
      echo "merge-local: stopped (rc=$rc); main, tags and $REPO untouched" >&2
    fi
  fi
}
trap cleanup EXIT

if [ ! -e "$WT/.git" ]; then
  git -C "$REPO" worktree prune   # a worktree a reboot took away is still registered
  git -C "$REPO" worktree add -q --detach "$WT" origin/main
fi
cd "$WT"
if [ "$STAGE" = 1 ]; then
  START=$(git rev-parse HEAD)   # the runner prepared the worktree; this merge goes on top of the batch so far
else
  git fetch -q origin
  git checkout -q --detach origin/main
  git reset -q --hard origin/main
  if [ -f scripts/extension_sync.py ]; then
    python3 scripts/extension_sync.py >/dev/null 2>&1 || true   # the commit hooks read the composed extensions
  fi
fi

REF="$BR"
git rev-parse -q --verify "refs/heads/$BR" >/dev/null || REF="origin/$BR"
git rev-parse -q --verify "$REF^{commit}" >/dev/null || { echo "merge-local: no branch $BR" >&2; exit 1; }
[ "$(git rev-list --count "HEAD..$REF")" -gt 0 ] || { echo "merge-local: $BR has nothing main lacks" >&2; exit 1; }

# #186 (12-06: main went red on the public boundary four times in one night; the merge ran no test for it). Judge
# the boundary with main's scanner and main's debts, before the merge and after it, and refuse only what the branch
# adds: a file further over its debt than on main. A main that is already red does not stop an unrelated merge.
BDIR="$(dirname "$WT")/boundary"
BOUNDARY_GATE=0
if [ -f scripts/devtools/public_operations_boundary.py ] && [ -f scripts/devtools/boundary_excess.py ]; then
  rm -rf "$BDIR" && mkdir -p "$BDIR"
  cp scripts/devtools/public_operations_boundary.py "$BDIR/scanner.py"
  cp scripts/devtools/boundary_excess.py "$BDIR/excess.py"
  cp release/public_operations_boundary.json "$BDIR/boundary.json"
  python3 "$BDIR/excess.py" "$BDIR" > "$BDIR/before.json" || { echo "merge-local: the boundary scan of main failed" >&2; exit 1; }
  BOUNDARY_GATE=1
fi

# #303 (12-06: a lane merged with a red test — the test and the merge were chained, nobody read the result). The merge
# runs the suite itself, on the merged tree, and refuses only the reds it adds: main's own reds (another lane's) never
# stop an unrelated merge. The judge is main's merge_test_gate.py, copied before the merge; main's result is kept per
# commit (each merge leaves its merged result as the next main's), so main is run only when that is missing.
# KURA_MERGE_TESTS=0 skips it (the merge tool's own tests, whose repositories have no suite).
TDIR="$(dirname "$WT")/test-gate"
TEST_GATE=0
if [ "$STAGE" != 1 ] && [ "${KURA_MERGE_TESTS:-1}" != 0 ] && [ -f scripts/merge_test_gate.py ] && [ -d tests ]; then
  mkdir -p "$TDIR/main"
  cp scripts/merge_test_gate.py "$TDIR/gate.py"
  MAIN_RESULT="$TDIR/main/$(git rev-parse HEAD).json"
  if [ ! -f "$MAIN_RESULT" ]; then
    echo "merge-local: running the suite on main first (no result kept for $(git rev-parse --short HEAD))"
    python3 "$TDIR/gate.py" run "$WT" "$MAIN_RESULT.part" && mv "$MAIN_RESULT.part" "$MAIN_RESULT" \
      || { echo "merge-local: the suite could not be run on main" >&2; exit 1; }
  fi
  TEST_GATE=1
fi

if [ "$KIND" = minor ]; then F='{a}.{b+1}.0'; else F='{a}.{b}.{c+1}'; fi
NEW=$(python3 -c "a,b,c=map(int,open('VERSION').read().split('.'));print(f'$F')")
while git rev-parse -q --verify "refs/tags/v$NEW" >/dev/null || git ls-remote --exit-code --tags origin "refs/tags/v$NEW" >/dev/null 2>&1; do
  NEW=$(python3 -c "a,b,c=map(int,'$NEW'.split('.'));print(f'{a}.{b}.{c+1}')")
done
[[ "$NEW" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
# The branch's own CHANGELOG lines (added since the merge base, headers dropped); else every commit subject.
LINES=$(git diff "HEAD...$REF" -- CHANGELOG.md | sed -n 's/^+\([^+]\)/\1/p' | grep -vE '^## |^[[:space:]]*$' || true)
[ -n "$LINES" ] || LINES=$(git log --reverse --no-merges --format=%s "HEAD..$REF")
# #235 (12-05: #224 merged before the ~/.pgpass it needed). What a branch needs outside git before it merges is a
# check: a commit trailer `Merge-Requires: <id>` names one in release/merge_checks.json, read from main (this
# worktree, before the merge) — a branch never brings the command it is judged by. Each runs here; one that fails
# or is unknown stops the merge. A CHANGELOG line asking for an outside step in words alone is refused.
REQS=$(git log --format='%(trailers:key=Merge-Requires,valueonly,separator=%x0A)' "HEAD..$REF" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | grep -v '^$' | sort -u || true)
if [ -z "$REQS" ] && printf '%s\n' "$LINES" | grep -qiE 'merge only after|merge after'; then
  echo "merge-local: the CHANGELOG says the merge waits on something ('MERGE ONLY AFTER …') but no commit declares it." >&2
  echo "  Name a check: a commit trailer 'Merge-Requires: <id>' with <id> in release/merge_checks.json (on main)." >&2
  exit 1
fi
for id in $REQS; do
  CMD=$(python3 -c 'import json,sys
try: c=json.load(open("release/merge_checks.json"))["checks"][sys.argv[1]]
except (OSError, ValueError, KeyError): sys.exit(1)
print(c["run"])' "$id") || { echo "merge-local: Merge-Requires: $id is not a check on main (release/merge_checks.json) — add it there first" >&2; exit 1; }
  if ! timeout 300 bash -c "$CMD" </dev/null >&2; then
    echo "merge-local: Merge-Requires: $id is not met yet — the merge waits (nothing changed)" >&2
    exit 1
  fi
  echo "merge-local: Merge-Requires: $id met"
done

git merge --no-ff --no-commit "$REF" >/dev/null 2>&1 || true
[ -f "$(git rev-parse --git-dir)/MERGE_HEAD" ] || { echo "merge-local: git refused to merge $BR" >&2; exit 1; }
OTHER=$(git diff --name-only --diff-filter=U | grep -vxE 'VERSION|CHANGELOG.md' || true)
[ -z "$OTHER" ] || { echo "merge-local: conflicts outside VERSION/CHANGELOG.md:" >&2; echo "$OTHER" >&2; exit 1; }
if [ "$BOUNDARY_GATE" = 1 ]; then
  python3 "$BDIR/excess.py" "$BDIR" > "$BDIR/after.json" || { echo "merge-local: the boundary scan of the merge failed" >&2; exit 1; }
  python3 - "$BDIR" "$BR" <<'P' || exit 1
import json, sys
from pathlib import Path
d, br = Path(sys.argv[1]), sys.argv[2]
before, after = json.loads((d / "before.json").read_text()), json.loads((d / "after.json").read_text())
grew = {p: v for p, v in after.items() if v["over"] > before.get(p, {}).get("over", 0)}
if grew:
    print(f"merge-local: {br} names this house's operations in product files (#186) — main does not:", file=sys.stderr)
    for p, v in sorted(grew.items()):
        hits = ", ".join(f"{h['line']}: {h['text']}" for h in v["first"])
        print(f"  {p}  +{v['over'] - before.get(p, {}).get('over', 0)}  ({hits})", file=sys.stderr)
    print("  Write the role (the lead, the tagger's lane) or the task number; tests/test_public_operations_boundary.py",
          file=sys.stderr)
    sys.exit(1)
P
fi
# A merge commit skips pre-commit: a pin made against an older main must not take a newer one back (kuralead 12-05).
python3 "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/pin_not_lowered.py" --base HEAD || { echo "merge-local: $BR would lower a pin (above)" >&2; exit 1; }
git checkout -q HEAD -- VERSION CHANGELOG.md
echo "$NEW" > VERSION
python3 - "$NEW" "$LINES" <<'P'
import sys, datetime
new, lines = sys.argv[1:]
s = open("CHANGELOG.md").read()
open("CHANGELOG.md", "w").write(f"## {new} — {datetime.date.today()}\n{lines.strip()}\n\n" + s)
P
git add VERSION CHANGELOG.md
[ -n "$(git diff --cached --name-only -- . ':!VERSION' ':!CHANGELOG.md')" ] \
  || { echo "merge-local: $BR changes nothing but VERSION/CHANGELOG.md" >&2; exit 1; }
if [ -f .kura-extensions.json ]; then
  COMPOSED=$(python3 -c "
import json, subprocess
placed = {f for e in json.load(open('.kura-extensions.json')).get('extensions', []) for f in e.get('files', [])}
staged = subprocess.run(['git', 'diff', '--cached', '--name-only'], capture_output=True, text=True, check=True).stdout.split()
print('\n'.join(sorted(placed & set(staged))))")
  [ -z "$COMPOSED" ] || { echo "merge-local: $BR brings in composed extension files (they come from the pins):" >&2; echo "$COMPOSED" >&2; exit 1; }
fi
if [ "$TEST_GATE" = 1 ]; then
  echo "merge-local: running the suite on the merged tree (#303)"
  # kura #452: a branch that moves a pin is tested with the extension it pins (no links, no prune: units stay on main's)
  if grep -q -- "--compose-only" scripts/extension_sync.py 2>/dev/null; then
    python3 scripts/extension_sync.py --compose-only >&2 \
      || { echo "merge-local: the merged pins could not be composed — the suite would not test what they bring" >&2; exit 1; }
  fi
  python3 "$TDIR/gate.py" run "$WT" "$TDIR/merged.json" || { echo "merge-local: the suite could not be run" >&2; exit 1; }
  python3 "$TDIR/gate.py" compare "$MAIN_RESULT" "$TDIR/merged.json" "$WT" || exit 1
fi
git commit -q -m "Merge branch '$BR' into 'main'" -m "$DESC, version $NEW"
git tag "v$NEW"
if [ "$STAGE" = 1 ]; then
  echo "merge-local: staged $(git rev-parse --short HEAD) as $NEW"
  exit 0
fi
nice -n 19 git push -q --atomic origin HEAD:refs/heads/main "refs/tags/v$NEW"
PUSHED=1
git fetch -q origin
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || { echo "merge-local: origin/main is not the pushed merge" >&2; exit 1; }
MERGED=$(git log --oneline -1)
MERGED_SHA=$(git rev-parse HEAD)

if [ "$(git -C "$REPO" branch --show-current)" = main ]; then
  git -C "$REPO" fetch -q origin
  git -C "$REPO" merge -q --ff-only origin/main \
    || echo "merge-local: $REPO did not fast-forward (it holds commits of its own) — left as is" >&2
  if [ -f "$REPO/scripts/extension_sync.py" ]; then
    (cd "$REPO" && python3 scripts/extension_sync.py >/dev/null 2>&1) \
      || echo "merge-local: extension_sync in $REPO failed — run python3 scripts/extension_sync.py there" >&2
  fi
else
  echo "merge-local: $REPO is not on main — not fast-forwarded" >&2
fi
# this merge's result is the next main's (keep the newest 30). Written after ~/kura moved: what watches this folder
# (kura-main-red-tasks@.path) runs ~/kura's code and must see this merge's version of it (12-06: it ran the old one)
if [ "$TEST_GATE" = 1 ]; then
  cp "$TDIR/merged.json" "$TDIR/main/$MERGED_SHA.json.part" && mv "$TDIR/main/$MERGED_SHA.json.part" "$TDIR/main/$MERGED_SHA.json"
  ls -t "$TDIR"/main/*.json 2>/dev/null | tail -n +31 | xargs -r rm -f
fi
echo "merged and pushed $MERGED as $NEW"
if [ -f "$REPO/scripts/kura_api_reload.py" ]; then
  if [ "$RELOAD" = 1 ]; then
    (cd "$REPO" && python3 scripts/kura_api_reload.py) || { echo "merge-local: kura_api_reload.py failed — do not restart kura-api; hand it to kura-cc-tagger" >&2; exit 1; }
  else
    echo "merge-local: next on primary: python3 scripts/kura_api_reload.py (or run this with --reload)"
  fi
fi
