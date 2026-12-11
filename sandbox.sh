#!/bin/bash
# bench sandbox: bwrap default-empty namespace, one synthetic home per invocation.
# Usage: BENCH_EV=<evidence dir> sandbox.sh REPO [--with-methodology] [--workdir REL] [--] CMD...
# REPO is bound at /home/user/work inside; REL (optional) is the linked-worktree
# subdirectory the session starts in. The methodology — every file of
# live-spec.html's collection in the artifact under test, LSPEC_SRC, as its own
# tool derives it (watch-nobackground) — is ro-bound at /home/user/methodology
# only with --with-methodology. A dirty LSPEC_SRC is refused (dl-artifact).
set -euo pipefail
EV=${BENCH_EV:?set BENCH_EV to the evidence dir for this run}
SRC=${LSPEC_SRC:?set LSPEC_SRC to the live-spec checkout under test (dl-artifact)}
if [ -n "$(git -C "$SRC" status --porcelain)" ]; then
  echo "sandbox.sh: LSPEC_SRC ($SRC) has uncommitted changes; the basis must be a commit (dl-artifact)" >&2; exit 2
fi
REPO=$1; shift
METHOD=0
if [ "${1:-}" = "--with-methodology" ]; then METHOD=1; shift; fi
WORKDIR=""
if [ "${1:-}" = "--workdir" ]; then WORKDIR=${2:-}; shift 2; fi
case "$WORKDIR" in *..*|/*) echo "sandbox.sh: --workdir must be a relative path below the repo" >&2; exit 2 ;; esac
[ "${1:-}" = "--" ] && shift

HERE=$(cd "$(dirname "$0")" && pwd)
HOME_SRC=${SANDBOX_HOME:-$EV/sandbox-homes/run}
OC=$(cat "$HERE/oc-inst.json")
if [ "$METHOD" != 1 ]; then OC=$(cat "$HERE/oc-oper.json"); fi

WORK=/home/user/work
ARGS=(
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/bin /sbin
  --symlink usr/lib /lib --symlink usr/lib /lib64
  --ro-bind /etc /etc --proc /proc --dev /dev --tmpfs /tmp
  --tmpfs /home/user
  --dir /home/user/.config --bind "$HOME_SRC/.config/opencode" /home/user/.config/opencode
  --dir /home/user/.local/share --bind "$HOME_SRC/.local/share/opencode" /home/user/.local/share/opencode
  --dir /home/user/Documents --bind "$REPO" "$WORK"
)
if [ "$METHOD" = 1 ]; then
  mapfile -t FILES < <("$HERE/methodology-files.sh" "$SRC")
  [ "${#FILES[@]}" -gt 0 ] || { echo "sandbox.sh: no methodology collection derived from $SRC" >&2; exit 2; }
  ARGS+=( --dir /home/user/methodology )
  for f in "${FILES[@]}"; do
    ARGS+=( --ro-bind "$SRC/$f" "/home/user/methodology/$f" )
  done
fi
ARGS+=( --setenv HOME /home/user --setenv OPENCODE_CONFIG_CONTENT "$OC"
  --chdir "${WORK}${WORKDIR:+/$WORKDIR}" --die-with-parent --unshare-all --share-net )
exec bwrap "${ARGS[@]}" "$@"
