#!/bin/bash
# wine-probe.sh — cheapest meaningful evidence that live-spec's *Windows* path
# works under the host's existing Wine, without a VM, model sessions or
# credentials. It is a probe, not a claim of real-Windows equivalence.
#
# What it does, all under $LSPEC_WINE_EV (never /tmp; a dedicated WINEPREFIX,
# never the user's normal ~/.wine):
#   1. downloads pinned CPython (Windows embeddable) and Git for Windows
#      PortableGit, verifying a pinned SHA256 and failing closed on mismatch;
#   2. runs the real live-spec lspec.py under Wine's Windows Python;
#   3. probes PortableGit linked worktrees (worktree add/list, .git, rev-parse);
#   4. drives the real msvcrt board lock (lspec.ParLock) from concurrent
#      processes and asserts the critical sections never overlap;
#   5. runs two and six concurrent `lspec announce` on one repository and
#      asserts the board stays valid and complete;
#   6. checks LF-vs-CRLF parity on the real live-spec.html collection and the
#      Git-for-Windows core.autocrlf interaction.
#
# It writes $LSPEC_WINE_EV/results/summary.json and exits nonzero if any
# assertion fails. Re-running is safe: downloads are hash-checked, scratch
# dirs are cleared, and the prefix is reused.
#
# Usage:
#   ./wine-probe.sh                       # uses ../live-spec beside the bench repo
#   LSPEC_SRC=/path/to/live-spec ./wine-probe.sh
#   LSPEC_WINE_EV=/persistent/dir ./wine-probe.sh
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
die() { echo "FATAL: $*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || die "missing required tool: $1"; }

# ---- pinned inputs (stable official HTTPS; hashes are the real bytes) ------
PY_VER="3.14.11"
PY_URL="https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip"
PY_SHA256="52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
GIT_TAG="v2.56.1.windows.2"
GIT_URL="https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/PortableGit-2.56.1.2-64-bit.7z.exe"
GIT_SHA256="61c3b2828a05e801c8b0f70abfd6df3d8af8c25dfd117d96aadb28f6f326f391"

# ---- locations -------------------------------------------------------------
EV_ROOT="${LSPEC_WINE_EV:-/home/user/lspec-bench-ev/wine-lspec}"
WINEPREFIX="${WINEPREFIX:-$EV_ROOT/wineprefix}"
DL="$EV_ROOT/downloads"
PYDIR="$EV_ROOT/python"
PGDIR="$EV_ROOT/portablegit"
WORK="$EV_ROOT/work"
LOGS="$EV_ROOT/logs"
RESULTS="$EV_ROOT/results"
PY="$PYDIR/python.exe"
GIT="$PGDIR/cmd/git.exe"

case "$EV_ROOT" in /tmp/*|/var/tmp/*) die "evidence dir must not be under /tmp: $EV_ROOT" ;; esac
case "$WINEPREFIX" in "$HOME/.wine"|"$HOME/.wine/") die "refusing to use the user's normal Wine prefix" ;; esac
export WINEPREFIX WINEDEBUG=-all WINEDLLOVERRIDES='mscoree,mshtml='

for t in curl unzip sha256sum python3 wine wineboot; do need "$t"; done
SEVENZ=$(command -v 7z || command -v 7za || command -v 7zr) || die "missing 7z/7za/7zr"
command -v wine >/dev/null || die "missing wine"

# ---- resolve the artifact under test (LSPEC_SRC, as the bench does) --------
if [ -z "${LSPEC_SRC:-}" ]; then
  common=$(git -C "$HERE" rev-parse --git-common-dir 2>/dev/null || true)
  mainrepo=""
  [ -n "$common" ] && mainrepo=$(cd "$(dirname "$common")" 2>/dev/null && pwd)
  for cand in "$HERE/../live-spec" ${mainrepo:+"$mainrepo/../live-spec"} "$HOME/Documents/live-spec"; do
    if [ -f "$cand/live-spec.html" ] && [ -f "$cand/lspec.py" ]; then SRC="$cand"; break; fi
  done
else
  SRC="$LSPEC_SRC"
fi
[ -n "${SRC:-}" ] || die "no live-spec checkout; set LSPEC_SRC"
[ -f "$SRC/live-spec.html" ] && [ -f "$SRC/lspec.py" ] || die "LSPEC_SRC lacks live-spec.html/lspec.py: $SRC"
SRC=$(cd "$SRC" && pwd)

mkdir -p "$DL" "$WORK" "$LOGS" "$RESULTS"

echo "== wine-probe: artifact=$SRC ev=$EV_ROOT prefix=$WINEPREFIX =="
echo "== wine: $(wine --version 2>/dev/null) =="

# ---- 1. download + verify + extract (fail closed) --------------------------
get() { # url dest sha
  if [ ! -f "$2" ]; then curl -fL --retry 3 -m 600 -o "$2" "$1" || die "download failed: $1"; fi
  got=$(sha256sum "$2" | awk '{print $1}')
  [ "$got" = "$3" ] || die "sha256 mismatch for $2: got $got want $3"
  echo "verified $(basename "$2") sha256=$got"
}
get "$PY_URL" "$DL/python-embed.zip" "$PY_SHA256"
get "$GIT_URL" "$DL/portablegit.7z.exe" "$GIT_SHA256"

if [ ! -x "$PY" ]; then
  unzip -q -o "$DL/python-embed.zip" -d "$PYDIR" || die "unzip python failed"
fi
if [ ! -x "$GIT" ]; then
  "$SEVENZ" x -y -o"$PGDIR" "$DL/portablegit.7z.exe" >"$LOGS/7z.log" 2>&1 || die "extract PortableGit failed"
fi

# ---- 2. isolated prefix + Windows PATH (so subprocess("git") resolves) -----
if [ ! -d "$WINEPREFIX/drive_c" ]; then
  wineboot --init >"$LOGS/wineboot.log" 2>&1 || die "wineboot failed"
fi
EV_WIN="Z:$(printf '%s' "$EV_ROOT" | sed 's#/#\\#g')"
WINPATH="C:\\windows\\system32;C:\\windows;C:\\windows\\system32\\wbem;C:\\windows\\system32\\WindowsPowershell\\v1.0;${EV_WIN}\\portablegit\\cmd"
wine reg add 'HKCU\Environment' /v Path /d "$WINPATH" /f >"$LOGS/reg.log" 2>&1 || die "reg add Path failed"

# ---- scratch: the real tool, and a minimal valid main fixture -------------
rm -rf "$WORK"/wtprobe "$WORK"/wt-a "$WORK"/ann2 "$WORK"/ann6 "$WORK"/crlf "$WORK"/eol \
       "$WORK"/lspec_core "$WORK"/lock_*.json "$WORK"/*.json "$WORK"/*.rc "$WORK"/*.successes \
       "$WORK"/boardtest.html* "$WORK"/ann_*.log "$WORK"/six_*.log "$WORK"/two_*.log
rm -f "$WORK"/*.log
cp "$SRC/lspec.py" "$WORK/lspec.py"
if [ -d "$SRC/lspec_core" ]; then
  cp -r "$SRC/lspec_core" "$WORK/lspec_core"
  rm -rf "$WORK/lspec_core/__pycache__"
fi
cat > "$WORK/main.html" <<'HTML'
<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8"><title>Probe main</title></head><body><main>
<h1>Probe main</h1>
<p id="p1">A probe claim lives here.</p>
</main></body></html>
HTML
cp "$WORK/main.html" "$WORK/maincopy.html"

# ---- embedded helpers (run under Windows Python inside Wine) --------------
cat > "$WORK/_env_probe.py" <<'PY'
import sys, os, platform, json
def ok(m):
    try:
        __import__(m); return True
    except Exception:
        return False
rec = {"python": sys.version.split()[0], "platform": platform.platform(),
       "os_name": os.name, "linesep": os.linesep,
       "fcntl_ok": ok("fcntl"), "msvcrt_ok": ok("msvcrt"), "numpy_ok": ok("numpy")}
try:
    import msvcrt
    rec["msvcrt_locking"] = hasattr(msvcrt, "locking")
    rec["LK_NBLCK"] = getattr(msvcrt, "LK_NBLCK", None)
except Exception as e:
    rec["msvcrt_locking"] = False
    rec["msvcrt_error"] = "%s: %s" % (type(e).__name__, e)
json.dump(rec, open(sys.argv[1], "w"))
print(json.dumps(rec))
PY

cat > "$WORK/_worktree_probe.py" <<'PY'
import subprocess, json, sys, os, shutil
root = os.path.abspath(sys.argv[1]); out = sys.argv[2]
shutil.rmtree(root, ignore_errors=True); os.makedirs(root)
def g(*a, cwd=root):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True)
rec = {}
try:
    rec["init_rc"] = g("init", "-q").returncode
    g("config", "user.email", "probe@example.invalid"); g("config", "user.name", "Wine Probe")
    g("config", "core.autocrlf", "false")
    with open(os.path.join(root, "a.txt"), "w") as f:
        f.write("line1\nline2\n")
    g("add", "a.txt"); rec["commit_rc"] = g("commit", "-q", "-m", "base").returncode
    wt = os.path.join(os.path.dirname(root), "wt-a")
    rec["worktree_add_rc"] = g("worktree", "add", wt, "-b", "feature-a").returncode
    lst = g("worktree", "list").stdout
    rec["list"] = lst
    rec["list_has_wt"] = "wt-a" in lst
    gf = open(os.path.join(wt, ".git")).read().strip()
    rec["gitfile"] = gf
    rec["gitfile_has_worktrees"] = "/worktrees/wt-a" in gf.replace("\\", "/")
    rec["revparse_head"] = g("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).stdout.strip()
    rec["ok"] = (rec["worktree_add_rc"] == 0 and rec["list_has_wt"]
                 and rec["gitfile_has_worktrees"] and rec["revparse_head"] == "feature-a")
except Exception as e:
    rec["ok"] = False; rec["error"] = "%s: %s" % (type(e).__name__, e)
json.dump(rec, open(out, "w")); print(json.dumps(rec))
PY

cat > "$WORK/_lock_child.py" <<'PY'
import sys, os, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lspec
try:
    import fcntl  # noqa: F401
    impl = "flock"
except ImportError:
    impl = "msvcrt"
tag = sys.argv[1]; hold = float(sys.argv[2]); t0 = time.time()
enter = leave = None; err = ""
try:
    with lspec.ParLock():
        enter = time.time(); time.sleep(hold); leave = time.time()
except Exception as e:
    err = "%s: %s" % (type(e).__name__, e)
rec = {"tag": tag, "impl": impl, "t0": t0, "enter": enter, "leave": leave, "err": err}
json.dump(rec, open("lock_%s.json" % tag, "w")); print(json.dumps(rec))
PY

cat > "$WORK/_board_verify.py" <<'PY'
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lspec
out = sys.argv[1]
try:
    tasks, events = lspec.par_load_valid()
    rec = {"valid": True, "tasks": len(tasks), "events": len(events),
           "work_tasks": sum(1 for r in tasks.values() if r.get("kind") == "work")}
except Exception as e:
    rec = {"valid": False, "error": "%s: %s" % (type(e).__name__, e),
           "tasks": -1, "events": -1, "work_tasks": -1}
json.dump(rec, open(out, "w")); print(json.dumps(rec))
PY

cat > "$WORK/_crlf_probe.py" <<'PY'
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lspec
def summarize(repo):
    repo = os.path.abspath(repo); main = os.path.join(repo, "live-spec.html")
    cwd = os.getcwd(); os.chdir(repo)
    try:
        col = lspec.Collection(main)
        return {"n_specs": len(col.specs), "specs": sorted(os.path.basename(p) for p in col.specs),
                "n_fails": len(col.fails), "fails": sorted(col.fails),
                "disconnected": sorted(col.disconnected), "orphans": sorted(col.orphans)}
    finally:
        os.chdir(cwd)
out = os.path.abspath(sys.argv[1])
lf = summarize(sys.argv[2]); crlf = summarize(sys.argv[3])
rec = {"identical": lf == crlf, "lf": lf, "crlf": crlf}
json.dump(rec, open(out, "w"))
print(json.dumps({"identical": rec["identical"], "lf_specs": lf["n_specs"],
                  "crlf_specs": crlf["n_specs"], "lf_fails": lf["n_fails"], "crlf_fails": crlf["n_fails"]}))
PY

winerun() { # cwd logfile cmd...
  local cwd="$1" log="$2"; shift 2
  ( cd "$cwd" && wine "$@" ) >>"$log" 2>&1
}

# ---- 3. Windows Python sees the platform it expects ------------------------
( cd "$WORK" && wine "$PY" _env_probe.py env.json ) >"$LOGS/env.log" 2>&1 || die "env probe failed"
( cd "$WORK" && wine "$PY" lspec.py --color never --help >/dev/null 2>&1 ); echo "$?" > "$WORK/help.rc"

# ---- 4. PortableGit linked worktrees under Wine ---------------------------
( cd "$WORK" && wine "$PY" _worktree_probe.py wtprobe worktree.json ) >"$LOGS/worktree.log" 2>&1 || die "worktree probe failed"

# ---- 5. the real msvcrt board lock: 3 concurrent holders, 1.5 s each ------
( cd "$WORK" && export LSPEC_BOARD=boardtest.html
  rm -f lock_a.json lock_b.json lock_c.json boardtest.html.lock
  wine "$PY" _lock_child.py a 1.5 >>"$LOGS/lock.log" 2>&1 &
  wine "$PY" _lock_child.py b 1.5 >>"$LOGS/lock.log" 2>&1 &
  wine "$PY" _lock_child.py c 1.5 >>"$LOGS/lock.log" 2>&1 &
  wait )

# ---- 6. two, then six, concurrent `lspec announce` on one repository ------
mk_repo() { # dir
  local d="$1"; rm -rf "$d"; mkdir -p "$d"
  cp "$WORK/lspec.py" "$WORK/main.html" "$SRC/.gitattributes" "$d"/ 2>/dev/null
  [ ! -d "$WORK/lspec_core" ] || cp -r "$WORK/lspec_core" "$d/"
  ( cd "$d" && wine "$GIT" init -q && wine "$GIT" config user.email p@example.invalid \
      && wine "$GIT" config user.name "Wine Probe" && wine "$GIT" config core.autocrlf false \
      && wine "$GIT" add -A && wine "$GIT" commit -q -m base ) >>"$LOGS/mkrepo.log" 2>&1
}
mk_repo "$WORK/ann2"
( cd "$WORK/ann2" && export LSPEC_BOARD_WAIT=180
  for i in 1 2; do wine "$PY" lspec.py announce --main main.html \
      --intent "two-way announcement $i" --scope "p$i" --done "done $i" >>"$LOGS/two_$i.log" 2>&1 & done
  wait )
n=0; for i in 1 2; do grep -aq 'announced task-' "$LOGS/two_$i.log" && n=$((n+1)); done; echo "$n" > "$WORK/ann2.successes"
( cd "$WORK/ann2" && wine "$PY" ../_board_verify.py ../ann2.board.json ) >>"$LOGS/ann2.log" 2>&1

mk_repo "$WORK/ann6"
( cd "$WORK/ann6" && export LSPEC_BOARD_WAIT=180
  for i in 1 2 3 4 5 6; do wine "$PY" lspec.py announce --main main.html \
      --intent "six-way announcement $i" --scope "p$i" --done "done $i" >>"$LOGS/six_$i.log" 2>&1 & done
  wait )
n=0; for i in 1 2 3 4 5 6; do grep -aq 'announced task-' "$LOGS/six_$i.log" && n=$((n+1)); done; echo "$n" > "$WORK/ann6.successes"
( cd "$WORK/ann6" && wine "$PY" ../_board_verify.py ../ann6.board.json ) >>"$LOGS/ann6.log" 2>&1

# ---- 7. CRLF parity on the real collection, and core.autocrlf -------------
mkdir -p "$WORK/crlf/lf" "$WORK/crlf/crlf"
for f in live-spec.html background.html portability.html parallel.html serve.html lspec.css; do
  [ -f "$SRC/$f" ] || continue
  cp "$SRC/$f" "$WORK/crlf/lf/$f"
  cp "$SRC/$f" "$WORK/crlf/crlf/$f"
done
python3 - "$WORK/crlf/crlf" <<'PY'
import os, sys
d = sys.argv[1]
for f in ("live-spec.html", "background.html", "portability.html", "parallel.html", "serve.html", "lspec.css"):
    p = os.path.join(d, f)
    if os.path.exists(p):
        b = open(p, "rb").read().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        open(p, "wb").write(b)
PY
( cd "$WORK" && wine "$PY" _crlf_probe.py crlf.json crlf/lf crlf/crlf ) >"$LOGS/crlf.log" 2>&1 || die "crlf probe failed"

mkdir -p "$WORK/eol/with" "$WORK/eol/without"
cp "$WORK/lspec.py" "$WORK/eol/with/" 2>/dev/null
[ -f "$SRC/.gitattributes" ] && cp "$SRC/.gitattributes" "$WORK/eol/with/"
cp "$WORK/lspec.py" "$WORK/eol/without/"
[ ! -d "$WORK/lspec_core" ] || cp -r "$WORK/lspec_core" "$WORK/eol/with/"
[ ! -d "$WORK/lspec_core" ] || cp -r "$WORK/lspec_core" "$WORK/eol/without/"
for side in with without; do
  ( cd "$WORK/eol/$side" && wine "$GIT" init -q && wine "$GIT" config user.email p@example.invalid \
      && wine "$GIT" config user.name "Wine Probe" && wine "$GIT" config core.autocrlf true \
      && wine "$GIT" add lspec.py && wine "$GIT" commit -q -m base \
      && rm -f lspec.py && wine "$GIT" checkout -- lspec.py ) >>"$LOGS/eol_$side.log" 2>&1
done
with_cr=$(tr -cd '\r' < "$WORK/eol/with/lspec.py" | wc -c | tr -d ' ')
without_cr=$(tr -cd '\r' < "$WORK/eol/without/lspec.py" | wc -c | tr -d ' ')
( cd "$WORK/eol/without" && wine "$PY" lspec.py --color never --help >/dev/null 2>&1 ); crlf_runs=$?
printf '{"with_cr": %s, "without_cr": %s, "crlf_runs_rc": %s}\n' "$with_cr" "$without_cr" "$crlf_runs" > "$WORK/eol.json"

# ---- 8. assert on the collected evidence and summarise --------------------
wine "$GIT" --version > "$WORK/git.version" 2>/dev/null || true

cat > "$WORK/_report.py" <<'PY'
import sys, os, json, subprocess, hashlib
ev, src, here = sys.argv[1], sys.argv[2], sys.argv[3]
work = os.path.join(ev, "work"); res = os.path.join(ev, "results")
os.makedirs(res, exist_ok=True)

def jload(name, default=None):
    try:
        with open(os.path.join(work, name)) as f: return json.load(f)
    except Exception: return default

def read_int(name, default=-1):
    try:
        with open(os.path.join(work, name)) as f: return int(f.read().strip())
    except Exception: return default

def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()

def git_at(cwd, *a):
    try:
        return subprocess.run(["git", "-C", cwd, *a], capture_output=True, text=True).stdout.strip()
    except Exception: return ""

env = jload("env.json", {}) or {}
help_rc = read_int("help.rc", 99)
wt = jload("worktree.json", {}) or {}
locks = [jload("lock_%s.json" % t, {}) or {} for t in ("a", "b", "c")]
ann2s = read_int("ann2.successes", -1); ann2b = jload("ann2.board.json", {}) or {}
ann6s = read_int("ann6.successes", -1); ann6b = jload("ann6.board.json", {}) or {}
crlf = jload("crlf.json", {}) or {}; eol = jload("eol.json", {}) or {}

def disjoint(recs):
    iv = sorted((r.get("enter"), r.get("leave")) for r in recs
                if r.get("enter") is not None and r.get("leave") is not None)
    if len(iv) != len(recs) or len(iv) < 2: return False, iv
    for (_, l1), (e2, _) in zip(iv, iv[1:]):
        if l1 > e2 + 0.05: return False, iv
    return True, iv

locks_ok, iv = disjoint(locks)
lock_impl = {r.get("impl") for r in locks}
lfs = crlf.get("lf") or {}; crs = crlf.get("crlf") or {}
checks = {
    "windows_python_runs_lspec": env.get("os_name") == "nt" and help_rc == 0,
    "platform_lock_branch_is_msvcrt": (env.get("fcntl_ok") is False and env.get("msvcrt_ok") is True
                                       and env.get("msvcrt_locking") is True),
    "portablegit_linked_worktree": wt.get("ok") is True,
    "msvcrt_lock_serializes": (len(locks) == 3 and all(r.get("err") == "" for r in locks)
                               and lock_impl == {"msvcrt"} and locks_ok),
    "two_concurrent_announce": (ann2s == 2 and ann2b.get("valid") is True
                                and ann2b.get("tasks") == 2 and ann2b.get("events") == 2),
    "six_concurrent_announce": (ann6s == 6 and ann6b.get("valid") is True
                                and ann6b.get("tasks") == 6 and ann6b.get("events") == 6),
    "crlf_parity_real_collection": crlf.get("identical") is True and lfs.get("n_specs") == crs.get("n_specs"),
    "autocrlf_and_gitattributes": (eol.get("with_cr") == 0 and (eol.get("without_cr") or 0) > 0
                                   and eol.get("crlf_runs_rc") == 0),
}
checks = {k: bool(v) for k, v in checks.items()}

try:
    wv = subprocess.run(["wine", "--version"], capture_output=True, text=True)
    wine_version = (wv.stdout.strip() or wv.stderr.strip() or "unknown")
except Exception:
    wine_version = "unknown"
try:
    git_version = open(os.path.join(work, "git.version")).read().strip() or "unknown"
except Exception:
    git_version = "unknown"

summary = {
    "probe": "wine-windows-path",
    "artifact_under_test": {
        "repo": src, "commit": git_at(src, "rev-parse", "HEAD"),
        "lspec_py_sha256": sha256(os.path.join(src, "lspec.py")),
        "live_spec_html_sha256": sha256(os.path.join(src, "live-spec.html")),
    },
    "bench_basis": {"repo": here, "commit": git_at(here, "rev-parse", "HEAD")},
    "tools": {"wine": wine_version, "windows_python": env.get("python"), "portablegit": git_version},
    "windows_python": {k: env.get(k) for k in
                       ("os_name", "platform", "linesep", "fcntl_ok", "msvcrt_ok", "msvcrt_locking", "numpy_ok")},
    "checks": checks,
    "lock_intervals": iv,
    "evidence": {"env": env, "worktree": wt, "locks": locks, "ann2": ann2b, "ann6": ann6b,
                 "ann2_successes": ann2s, "ann6_successes": ann6s,
                 "crlf": {"identical": crlf.get("identical"), "lf_n_specs": lfs.get("n_specs"),
                          "crlf_n_specs": crs.get("n_specs"), "lf_n_fails": lfs.get("n_fails"),
                          "crlf_n_fails": crs.get("n_fails")},
                 "eol": eol},
    "limitations": [
        "Wine is not a Windows kernel: msvcrt.locking is Wine's LockFile over a Z: path; equality with a real Windows host is not claimed.",
        "Windows-created linked-worktree gitfiles record Z:/<unix-path>, not a native Windows drive letter.",
        "numpy is absent from the embeddable Python, so lspec find is unavailable; every other verb runs.",
        "Timing under Wine is not a performance claim.",
        "PortableGit 2.56.1.windows.2; other Git-for-Windows builds may differ.",
    ],
}
summary["overall_pass"] = all(checks.values())

print("wine-probe summary (artifact %s)" % summary["artifact_under_test"]["commit"][:12])
for k, v in checks.items():
    print("  %-34s %s" % (k, "PASS" if v else "FAIL"))
print("  %-34s %s" % ("overall", "PASS" if summary["overall_pass"] else "FAIL"))
with open(os.path.join(res, "summary.json"), "w") as f:
    json.dump(summary, f, indent=2)
print("wrote %s" % os.path.join(res, "summary.json"))
sys.exit(0 if summary["overall_pass"] else 1)
PY

python3 "$WORK/_report.py" "$EV_ROOT" "$SRC" "$HERE"
