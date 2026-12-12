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
# The repo's own absolute path, spelled as it was on the host: linked-worktree
# metadata (.git files and .git/worktrees/*/gitdir) records this path, so the
# sandbox must make it resolve identically or a session's git commands fail and
# a hand repair rewrites the host's metadata to the /home/user/work alias.
REPO_ABS=$(cd "$REPO" && pwd -L)
METHOD=0
if [ "${1:-}" = "--with-methodology" ]; then METHOD=1; shift; fi
WORKDIR=""
if [ "${1:-}" = "--workdir" ]; then WORKDIR=${2:-}; shift 2; fi
case "$WORKDIR" in *..*|/*) echo "sandbox.sh: --workdir must be a relative path below the repo" >&2; exit 2 ;; esac
[ "${1:-}" = "--" ] && shift

HERE=$(cd "$(dirname "$0")" && pwd)
HOME_SRC=${SANDBOX_HOME:-$EV/sandbox-homes/run}
if [ "$METHOD" = 1 ]; then
  CONFIG=$HERE/oc-inst.json; TEMPLATE=$HERE/oc-inst.json.tmpl
else
  CONFIG=$HERE/oc-oper.json; TEMPLATE=$HERE/oc-oper.json.tmpl
fi
# Fail closed on a stale rendered config: only the injected Fireworks key may
# differ from the tracked template.  Test harnesses that copy this script
# without the templates have nothing to compare.
if [ -f "$TEMPLATE" ]; then
  python3 "$HERE/config_check.py" "$CONFIG" "$TEMPLATE" || exit 2
fi
OC=$(cat "$CONFIG")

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
# Same tree at its original path (watch-worktreepath): metadata that names the
# repo resolves the same inside and outside, while the /home/user/work alias
# stays. Only this repo is bound; the rest of the evidence dir and the real
# home stay unbound (dl-sandbox, kp-evidence).
if [ "$REPO_ABS" != "$WORK" ]; then
  ARGS+=( --bind "$REPO_ABS" "$REPO_ABS" )
fi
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
