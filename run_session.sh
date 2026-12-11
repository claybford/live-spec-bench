#!/bin/bash
# bench session runner: one cold opencode session in a sandbox with a fresh synthetic home.
# Usage: BENCH_EV=<evidence dir> run_session.sh REPO_DIR inst|oper BRIEFFILE TAG
# REPO_DIR is the host path of the instance repo; TAG names transcript/metrics files.
# BENCH_WORKDIR (optional) is a subdirectory of REPO, for a linked worktree;
# BENCH_NAME overrides the artifact name; BENCH_MODEL selects the model;
# BENCH_HARNESS is opencode (the only executable adapter here).
set -euo pipefail
EV=${BENCH_EV:?set BENCH_EV to the evidence dir for this run}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$1; PROFILE=$2; BRIEF=$3; TAG=$4
WORKDIR=${BENCH_WORKDIR:-}
NAME=${BENCH_NAME:-$(basename "$REPO")-$TAG}
TARGET=$REPO${WORKDIR:+/$WORKDIR}
HARNESS=${BENCH_HARNESS:-opencode}
MODEL=${BENCH_MODEL:-fireworks-ai/accounts/fireworks/models/glm-5p3-flash#high}
if [ "$HARNESS" != "opencode" ]; then
  echo "run_session.sh: BENCH_HARNESS=$HARNESS is not executable here: zeditor 1.31.0 exposes only GUI open/wait/diff, not a headless run or agent entry point; use opencode (bench-spec watch-fanoutzed)" >&2
  exit 2
fi
HOME_DIR=$EV/sandbox-homes/h-$NAME-$$
rm -rf "$HOME_DIR"; cp -a "$EV/sandbox-homes/template" "$HOME_DIR"
METHOD_FLAG=""
if [ "$PROFILE" = "inst" ]; then METHOD_FLAG="--with-methodology"; fi
mkdir -p "$EV/transcripts" "$EV/metrics" "$EV/briefs-used"
cp "$BRIEF" "$EV/briefs-used/$NAME.txt"   # delivered bytes per session (verify-route)
printf '%s\n' "$HARNESS" > "$EV/metrics/$NAME.harness"
printf '%s\n' "$MODEL" > "$EV/metrics/$NAME.model"
date +%s%3N > "$EV/metrics/$NAME.start"
RC=0
SANDBOX_HOME=$HOME_DIR BENCH_EV=$EV "$HERE/sandbox.sh" "$REPO" $METHOD_FLAG --workdir "$WORKDIR" -- \
  opencode run --standalone --format json -m "$MODEL" \
  "$(cat "$BRIEF")" > "$EV/transcripts/$NAME.jsonl" 2> "$EV/transcripts/$NAME.stderr" || RC=$?
python3 "$HERE/extract_metrics.py" "$HOME_DIR/.local/share/opencode/opencode.db" \
  "$EV/metrics/$NAME.json" "$NAME" || true
# end-of-session git state: the cell's HEAD once the session has returned and
# its metrics are extracted; its presence is half of done (dl-completion)
git -C "$TARGET" rev-parse HEAD 2>/dev/null > "$EV/metrics/$NAME.head" || echo unborn > "$EV/metrics/$NAME.head"
date +%s%3N > "$EV/metrics/$NAME.end"
rm -rf "$HOME_DIR"
exit "$RC"
