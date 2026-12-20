#!/usr/bin/env python3
"""native_process_probe.py - a bench-local process and timing probe.

It builds a disposable three-worker / orchestrator (O) fixture from the
artifact under test (``LSPEC_SRC``), drives every gate call as a *fresh*
Python process, and records three kinds of evidence:

* wall time around each fresh CLI process and each git process,
* raw Git ``GIT_TRACE2_EVENT`` JSONL for every measured span, from which the
  probe counts git processes, child processes, hook invocations and hook
  wall time, and
* opt-in ``LSPEC_SUBPROCESS_TRACE`` JSONL from every measured CLI and hook
  process, aggregated by call site and executable kind.

The fixture and the replay mirror live-spec's
``tests/test_lspec.py::ParallelCandidateErrors`` three-worker replay: w1
changes a dependent, w2 changes its target, w3 adds a file outside the
collection, and O integrates them sequentially while an owed review is
preserved and then cleared before the next merge.  As in that replay, w2's
branch commit and O's first two-parent merge stay ungated so the owed review
survives; every other commit, including the review and the final merge, runs
through the real hooks.

A merge-history ladder runs that same measured replay over fresh fixtures at
sizes 1, 2, 4 and 8.  Before each measured replay, setup integrates that many
historical two-parent merges into w3's branch.  Each historical merge is a
real gated merge with a receipt and hook spans; setup time is recorded apart
from every measured span.  The measured files and final contents are the same
at every size; only the number of historical merges (and the appended
``history.html`` entries they carry) varies.  A single-size run over the
measured replay remains available for focused tests.

The probe is deliberately local-board-only and offline during measurement:
the fixture has no remotes, tracking imports are absent, and
``LSPEC_NO_WARM`` / ``LSPEC_NO_VERSION`` keep ``start`` from warming or
checking upstream.  It never imports ``lspec``; every gate invocation is a
``subprocess`` call.

Modes:
  local-linux   run the fixture and measurements on this host.
  windows-ssh   upload this script to a Windows host over SSH and run the
                same probe there.  Connection parameters are CLI arguments;
                no password or key material is embedded.

Evidence (outside the repository, on persistent storage):
  <evidence>/summary.json       sanitized summary (no absolute paths)
  <evidence>/ladder.json        per-size ladder rollup (ladder runs only)
  <evidence>/trace2/*.jsonl     raw GIT_TRACE2_EVENT streams, one per span
  <evidence>/subprocess/<span>  raw LSPEC_SUBPROCESS_TRACE JSONL per process
  <evidence>/logs/*.out|.err    raw command output (paths allowed; raw evidence)
  <evidence>/history-manifest.json  raw historical-merge audit (setup)
  <evidence>/logs-remote/       remote logs copied back after a Windows run
  <evidence>/subprocess-remote/ remote subprocess traces copied back

A ladder run writes each size under <evidence>/sizes/<N>/ with that same
layout, so every size's raw evidence is preserved.

Exit status: 0 all checks passed; 1 a probe check failed; 2 invalid input or
fixture (including a dirty LSPEC_SRC, a missing required verb, or an artifact
without LSPEC_SUBPROCESS_TRACE).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROBE_VERSION = 1
DEFAULT_MAIN = "main.html"
BASE_BRANCH = "main"
WORKER_BRANCHES = ("w1", "w2", "w3")
START_SPANS = tuple("%s-start" % role for role in WORKER_BRANCHES) + (
    "o-start",
    "o-start-review-owed",
    "o-start-final",
    "o-start-resume",
)
REQUIRED_VERBS = ("start", "reconcile", "finish", "review")
LADDER_SIZES = (1, 2, 4, 8)
SUBPROCESS_TRACE_ENV = "LSPEC_SUBPROCESS_TRACE"
SUBPROCESS_SCHEMA = "lspec-subprocess-trace-v1"
SUBPROCESS_FILE_GLOB = "lspec-subprocess-*.jsonl"
WINDOWS_LIMITATION_PREFIX = "Windows measurement:"
SUBPROCESS_REQUIRED = (
    "time",
    "process",
    "call_function",
    "call_line",
    "call_file",
    "argv",
    "resolved",
    "kind",
    "cwd",
    "wall_seconds",
    "returncode",
    "error",
)
TEMP_PREFIXES = ("/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp")
REVIEW_OWED_RE = re.compile(r"REVIEW OWED(?:\s*\((\d+)\)|\s*:?\s*([^\n]*))?", re.I)
TOKEN_RE = re.compile(r"token:\s*([0-9a-fA-F]+)")
ITEM_RE = re.compile(r"ITEM\s+\d+\s+of\s+\d+\s+\[([\w-]+)\]")
READ_PROBE_RE = re.compile(
    r"probe:\s*the id'd element that directly follows #(\S+)", re.I
)
READ_FILE_RE = re.compile(r"read (\S+) whole", re.I)
DESCRIBED_RE = re.compile(r"\[described\]\s+how is (\S+) disposed\?", re.I)
ID_RE = re.compile(r'\bid="([^"]+)"')
HISTORY_ID_RE = re.compile(r'\bid="hist-(\d+)"')


class ProbeError(Exception):
    """A probe check failed; EXIT is the process status the CLI should use."""

    def __init__(self, message, exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


# --------------------------------------------------------------------------
# small helpers


def now_utc():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def parse_time(text):
    """Trace2 timestamps are RFC3339 UTC with a trailing Z."""
    if not text:
        return None
    return _dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=_dt.timezone.utc
    )


def iso_delta_seconds(start, end):
    a, b = parse_time(start), parse_time(end)
    if a is None or b is None:
        return None
    return max(0.0, (b - a).total_seconds())


def is_temp_path(path):
    text = str(path).replace("\\", "/").lower()
    return any(
        text == prefix or text.startswith(prefix + "/") for prefix in TEMP_PREFIXES
    )


def sanitize_text(text, roots):
    if text is None:
        return None
    out = str(text)
    for token, value in roots:
        if value:
            out = out.replace(str(value), token)
    return out


def sanitize_argv(argv, roots):
    return [sanitize_text(a, roots) for a in argv]


def start_spans_ok(records):
    """True only when every expected start span ran and exited 0.

    Reconcile, review and other gate spans may intentionally exit 1 while
    they still have questions to answer; start has no such contract.
    """
    seen = {rec.name: rec.rc for rec in records if rec.name in START_SPANS}
    return set(seen) == set(START_SPANS) and all(rc == 0 for rc in seen.values())


def git_dir_for_repo(repo):
    """Resolve REPO's per-worktree git dir without starting Git.

    Matches live-spec's state layout: state files live in ``<git-dir>/lspec/``.
    A normal checkout's ``.git`` is that directory; a linked worktree's
    ``.git`` file names it.  Path handles both Linux and Windows separators.
    """
    repo = Path(repo)
    dotgit = repo / ".git"
    try:
        if dotgit.is_dir():
            return dotgit.resolve()
        if dotgit.is_file():
            lines = dotgit.read_text(encoding="utf-8", errors="replace").splitlines()
            line = lines[0].strip() if lines else ""
            if line.lower().startswith("gitdir:"):
                target = line.split(":", 1)[1].strip()
                if target:
                    path = Path(target)
                    if not path.is_absolute():
                        path = repo / path
                    return path.resolve()
        if (repo / "HEAD").is_file() and (repo / "objects").is_dir():
            return repo.resolve()
    except OSError as exc:
        raise ProbeError("cannot resolve git dir for %s: %s" % (repo, exc))
    raise ProbeError("cannot resolve git dir for %s" % repo)


def repo_state_path(repo, name):
    """Path of a live-spec state file such as handoff.json or request.json."""
    return git_dir_for_repo(repo) / "lspec" / name


def read_repo_state(repo, name):
    """Read a live-spec state JSON object for REPO, failing closed."""
    path = repo_state_path(repo, name)
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise ProbeError("cannot read live-spec state %s: %s" % (name, exc))
    if not isinstance(data, dict):
        raise ProbeError("live-spec state %s is not a JSON object" % name)
    return data


def resume_floor_carried(handoff, request):
    """True when a resumed request carries finish's handoff head/floor."""
    handoff = handoff if isinstance(handoff, dict) else {}
    request = request if isinstance(request, dict) else {}
    expected = handoff.get("floor") or handoff.get("head")
    return (
        isinstance(expected, str)
        and bool(expected)
        and request.get("floor") == expected
    )


def network_commands(start_events):
    """Git argv that would reach a network, from trace2 start events."""
    bad = []
    for event in start_events:
        argv = event.get("argv") or []
        if not argv:
            continue
        exe = Path(argv[0]).name.lower()
        if exe not in ("git", "git.exe"):
            continue
        for verb in argv[1:]:
            if verb in ("fetch", "push", "ls-remote", "clone", "pull"):
                bad.append(argv)
                break
    return bad


# --------------------------------------------------------------------------
# fixture


_MAIN = """<html><body><main>
<h1 id="top">Main</h1>
<p id="status">Status: forward design. Locked: nothing. Open: nothing. Top risk: none.</p>
<p id="directive">Ethos: keep the fixture minimal.</p>
<p id="conventions">Conventions: read main whole.</p>
<p>Four cornerstones and two principles; five regime differences, the five differences.</p>
<h2 data-count="c=cornerstones p=principles">C</h2>
<h3 id="c1">I</h3><h3 id="c2">II</h3><h3 id="c3">III</h3><h3 id="c4">IV</h3>
<h4 id="p1">P1</h4><h4 id="p2">P2</h4>
<ul id="regime-diffs" data-count="differences"><li>a</li><li>b</li><li>c</li><li>d</li><li>e</li></ul>
<p id="claim">This design needs <a rel="depends-on" href="motor.html#power">motor power</a>.</p>
<h2 id="params">Key Parameters</h2><p>No separate parameters.</p>
<h2 id="open">Open Items</h2><p>None.</p>
<h2 id="fence">Out of Scope</h2><p>Nothing.</p>
<h2 id="record">Record</h2><p>Git.</p>
<h2 id="log">Decision Log</h2>
<table>
<tr id="dl-split-motor"><td><code>dl-split-motor</code> <a href="motor.html">motor.html</a> holds the drive</td><td>keep in main</td><td>own clock.</td></tr>
{extra}
</table>
</main></body></html>
<!-- github.com/claybford/live-spec @ 0123456. Clayton Ford, 2026. MIT. -->"""

_MOTOR = """<html><body><main>
<h1 id="top">Motor</h1>
<p id="power">120 kW, see <a href="main.html#claim">main</a>.</p>
{extra}
</main></body></html>"""

_SPLIT_HISTORY = (
    '<tr id="dl-split-history"><td><code>dl-split-history</code> '
    '<a href="history.html">history.html</a> holds integrated merge history</td>'
    "<td>keep in main</td><td>its own log.</td></tr>"
)

_HISTORY = """<html><body><main>
<h1 id="top">History</h1>
<h2 id="entries">Merge history</h2>
<ul id="merge-log"><li id="hist-base">seed</li></ul>
</main></body></html>"""


def _plain(argv, cwd=None, check=True, env=None):
    r = subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        errors="replace",
        env=env,
    )
    if check and r.returncode:
        raise ProbeError(
            "%s: %s" % (" ".join(map(str, argv)), (r.stderr or r.stdout).strip()),
            exit_code=2,
        )
    return r


def copy_tool(src, repo):
    """Copy the carried tool set, reusing fanout.copy_tool when importable."""
    try:
        sys.path.insert(0, str(HERE))
        import fanout  # type: ignore

        fanout.copy_tool(Path(src), Path(repo))
        return
    except Exception:
        pass
    finally:
        try:
            sys.path.remove(str(HERE))
        except ValueError:
            pass
    for name in ("lspec.py", "lspec.css", "serve.sh", "serve.bat", ".gitattributes"):
        source = Path(src) / name
        if source.is_file():
            shutil.copy2(source, Path(repo) / name)
    for name in ("hooks", "models", "util", "lspec_core"):
        source = Path(src) / name
        if source.is_dir():
            shutil.copytree(
                source,
                Path(repo) / name,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__"),
            )


def load_live_fixture(src):
    """Reuse live-spec's own fixture constants when the checkout carries them."""
    testfile = Path(src) / "tests" / "test_lspec.py"
    if not testfile.is_file():
        return None
    import importlib.util

    name = "_native_probe_live_tests"
    spec = importlib.util.spec_from_file_location(name, testfile)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    old_path = list(sys.path)
    try:
        sys.path.insert(0, str(src))
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        return None
    finally:
        sys.path[:] = old_path
    if not hasattr(module, "MAIN") or not hasattr(module, "MOTOR"):
        return None
    return module


def install_hooks(repo):
    gitdir = _plain(
        [
            "git",
            "-C",
            str(repo),
            "rev-parse",
            "--path-format=absolute",
            "--git-path",
            "hooks",
        ]
    ).stdout.strip()
    Path(gitdir).mkdir(parents=True, exist_ok=True)
    for name in ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"):
        source = Path(repo) / "hooks" / name
        if not source.is_file():
            continue
        target = Path(gitdir) / name
        if target.exists() or target.is_symlink():
            target.unlink()
        try:
            target.symlink_to(Path("..") / ".." / "hooks" / name)
        except OSError:
            shutil.copy2(source, target)
            try:
                target.chmod(target.stat().st_mode | 0o111)
            except OSError:
                pass


def write_fixture(repo, src):
    """Create the seed commit, hooks and three linked worktrees."""
    repo = Path(repo)
    if repo.exists():
        raise ProbeError("fixture directory already exists: %s" % repo, exit_code=2)
    repo.mkdir(parents=True)
    helpers = load_live_fixture(src)
    main = (getattr(helpers, "MAIN", _MAIN)).format(extra=_SPLIT_HISTORY)
    motor = (getattr(helpers, "MOTOR", _MOTOR)).format(extra="")
    if "dl-split-history" not in main:
        raise ProbeError(
            "fixture main template does not carry the history split row; "
            "the historical-merge ladder needs a collection file it can grow",
            exit_code=2,
        )
    (repo / "main.html").write_text(main, encoding="utf-8")
    (repo / "motor.html").write_text(motor, encoding="utf-8")
    (repo / "history.html").write_text(_HISTORY, encoding="utf-8")
    copy_tool(src, repo)
    _plain(["git", "-C", str(repo), "init", "-q"])
    _plain(
        ["git", "-C", str(repo), "symbolic-ref", "HEAD", "refs/heads/" + BASE_BRANCH]
    )
    _plain(["git", "-C", str(repo), "add", "-A"])
    _plain(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=bench@local",
            "-c",
            "user.name=bench",
            "commit",
            "-q",
            "--no-verify",
            "-m",
            "seed: native process probe fixture",
        ]
    )
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8") as fh:
        fh.write(
            "\n" + "\n".join("wt-%s/" % w for w in WORKER_BRANCHES) + "\nwt-hist/\n"
        )
    install_hooks(repo)
    for role in WORKER_BRANCHES:
        _plain(
            [
                "git",
                "-C",
                str(repo),
                "worktree",
                "add",
                "-q",
                "-b",
                role,
                "wt-%s" % role,
                BASE_BRANCH,
            ]
        )
    return repo


def validate_src(src):
    src = Path(src).resolve()
    if not (src / "lspec.py").is_file():
        raise ProbeError("LSPEC_SRC has no lspec.py: %s" % src, exit_code=2)
    if not (src / "hooks").is_dir():
        raise ProbeError("LSPEC_SRC has no hooks/: %s" % src, exit_code=2)
    package = src / "lspec_core"
    if package.exists() and not (package / "__init__.py").is_file():
        raise ProbeError(
            "LSPEC_SRC has an incomplete lspec_core package: %s" % src,
            exit_code=2,
        )
    top = _plain(["git", "-C", str(src), "rev-parse", "--show-toplevel"], check=False)
    if top.returncode:
        raise ProbeError("LSPEC_SRC is not a git checkout: %s" % src, exit_code=2)
    status = _plain(["git", "-C", str(src), "status", "--porcelain=v1"])
    if status.stdout.strip():
        raise ProbeError(
            "LSPEC_SRC has uncommitted changes; a probe basis must be a commit",
            exit_code=2,
        )
    commit = _plain(["git", "-C", str(src), "rev-parse", "HEAD"]).stdout.strip()
    help_text = _plain(
        [sys.executable, str(src / "lspec.py"), "--help"], check=False
    ).stdout
    missing = [v for v in REQUIRED_VERBS if v not in help_text]
    if missing:
        raise ProbeError(
            "the artifact under test lacks required verb(s): %s" % ", ".join(missing),
            exit_code=2,
        )
    main_name = "live-spec.html"
    main_path = src / main_name
    tool_sources = [src / "lspec.py"]
    if package.is_dir():
        tool_sources += sorted(package.rglob("*.py"))
    tool_text = ""
    for path in tool_sources:
        try:
            tool_text += path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass
    return {
        "path": src,
        "commit": commit,
        "lspec_py_sha256": sha256_file(src / "lspec.py"),
        "main_html_sha256": sha256_file(main_path) if main_path.is_file() else None,
        "has_announce": "announce" in help_text,
        "has_claim": "claim" in help_text,
        "has_board": "board" in help_text,
        "has_subprocess_trace": SUBPROCESS_TRACE_ENV in tool_text,
    }


def validate_evidence_dir(path, repo_roots, allow_temp=False):
    path = Path(path).resolve()
    if not allow_temp and is_temp_path(path):
        raise ProbeError(
            "evidence must be on persistent storage, not a temp directory: %s" % path,
            exit_code=2,
        )
    for root in repo_roots:
        root = Path(root).resolve()
        if path == root or root in path.parents:
            raise ProbeError(
                "evidence must live outside the repository: %s" % path, exit_code=2
            )
    return path


# --------------------------------------------------------------------------
# span runner


@dataclasses.dataclass
class Span:
    name: str
    kind: str
    role: str
    cwd: str
    argv: list
    trace_file: str
    subprocess_dir: str
    sid: str
    rc: int
    wall_s: float
    stdout: str
    stderr: str
    phase: str = "measure"


class Runner:
    def __init__(self, fixture, evidence, python, main_name=DEFAULT_MAIN, timeout=120):
        self.fixture = Path(fixture)
        self.evidence = Path(evidence)
        self.python = python
        self.main_name = main_name
        self.timeout = timeout
        self.run_id = "%s-%d" % (
            time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()),
            os.getpid(),
        )
        self.trace_dir = self.evidence / "trace2"
        self.log_dir = self.evidence / "logs"
        self.subprocess_dir = self.evidence / "subprocess"
        self.trace_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.subprocess_dir.mkdir(parents=True, exist_ok=True)
        self.records = []
        self._lock = threading.Lock()
        self._seq = 0
        self.phase = "measure"

    def set_phase(self, phase):
        """'setup' spans are excluded from measured totals and timing."""
        self.phase = phase

    def _next_id(self, name):
        with self._lock:
            seq = self._seq
            self._seq += 1
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-")[:48] or "span"
        return "%03d-%s" % (seq, slug)

    def _env(self, trace_file, sid, session, extra=None, subprocess_dir=None):
        env = dict(os.environ)
        for key in list(env):
            if (
                key.startswith("GIT_TRACE")
                or key == "GIT_TRACE2_PARENT_SID"
                or key == SUBPROCESS_TRACE_ENV
            ):
                env.pop(key, None)
        env.update(
            {
                "GIT_TRACE2_EVENT": str(trace_file),
                "GIT_TRACE2_PARENT_SID": sid,
                "LSPEC_NO_WARM": "1",
                "LSPEC_NO_VERSION": "1",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        if subprocess_dir is not None:
            env[SUBPROCESS_TRACE_ENV] = str(subprocess_dir)
        if session:
            env["LSPEC_SESSION"] = session
        if extra:
            env.update(extra)
        return env

    def span(self, name, kind, role, cwd, argv, session=None, extra=None, timeout=None):
        span_id = self._next_id(name)
        trace_file = (self.trace_dir / ("%s.jsonl" % span_id)).resolve()
        subprocess_dir = (self.subprocess_dir / span_id).resolve()
        subprocess_dir.mkdir(parents=True, exist_ok=True)
        sid = "probe-%s-%s" % (self.run_id, span_id)
        env = self._env(trace_file, sid, session, extra, subprocess_dir=subprocess_dir)
        began = time.perf_counter()
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd),
                env=env,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout if timeout is not None else self.timeout,
            )
            rc, out, err = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            rc = 124
            out = exc.stdout or ""
            err = (exc.stderr or "") + "\nTIMEOUT after %ss" % (
                timeout if timeout is not None else self.timeout
            )
        took = time.perf_counter() - began
        record = Span(
            name=name,
            kind=kind,
            role=role,
            cwd=str(cwd),
            argv=list(argv),
            trace_file=str(trace_file),
            subprocess_dir=str(subprocess_dir),
            sid=sid,
            rc=rc,
            wall_s=took,
            stdout=out,
            stderr=err,
            phase=self.phase,
        )
        with self._lock:
            self.records.append(record)
        (self.log_dir / ("%s.out" % span_id)).write_text(
            out, encoding="utf-8", errors="replace"
        )
        (self.log_dir / ("%s.err" % span_id)).write_text(
            err, encoding="utf-8", errors="replace"
        )
        if rc == 124:
            raise ProbeError("command timed out: %s" % " ".join(map(str, argv)))
        return record

    def cli(self, name, role, repo, *args, session=None, extra=None, timeout=None):
        argv = [
            self.python,
            str(Path(repo) / "lspec.py"),
            "--main",
            self.main_name,
            *args,
        ]
        return self.span(
            name,
            "cli",
            role,
            repo,
            argv,
            session=session,
            extra=extra,
            timeout=timeout,
        )

    def git(self, name, role, repo, *args, session=None, extra=None, timeout=None):
        argv = ["git", "-C", str(repo), *args]
        return self.span(
            name,
            "git",
            role,
            repo,
            argv,
            session=session,
            extra=extra,
            timeout=timeout,
        )


def empty_hooks_dir(repo):
    gitdir = _plain(
        ["git", "-C", str(repo), "rev-parse", "--absolute-git-dir"]
    ).stdout.strip()
    path = Path(gitdir) / "probe-empty-hooks"
    path.mkdir(parents=True, exist_ok=True)
    return path


# --------------------------------------------------------------------------
# trace2 parsing


def parse_trace2(path):
    events = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return {
            "events": 0,
            "git_processes": 0,
            "git_children": 0,
            "hook_children": 0,
            "hook_spans": [],
            "max_sid_depth": 0,
            "network": [],
            "error": "cannot read trace file",
        }
    starts = [e for e in events if e.get("event") == "start"]
    child_starts = [e for e in events if e.get("event") == "child_start"]
    child_exits = {
        (e.get("sid"), e.get("child_id")): e
        for e in events
        if e.get("event") == "child_exit"
    }
    hook_children = [e for e in child_starts if e.get("child_class") == "hook"]
    hook_spans = []
    for child in hook_children:
        key = (child.get("sid"), child.get("child_id"))
        exited = child_exits.get(key)
        hook_spans.append(
            {
                "name": child.get("hook_name") or (child.get("argv") or ["?"])[0],
                "start": child.get("time"),
                "end": exited.get("time") if exited else None,
                "duration_s": iso_delta_seconds(
                    child.get("time"), exited.get("time") if exited else None
                ),
            }
        )
    depths = [str(e.get("sid", "")).count("/") for e in events if e.get("sid")]
    return {
        "events": len(events),
        "git_processes": len(starts),
        "git_children": len(child_starts),
        "hook_children": len(hook_children),
        "hook_spans": hook_spans,
        "max_sid_depth": max(depths) if depths else 0,
        "network": network_commands(starts),
        "error": None,
    }


# --------------------------------------------------------------------------
# opt-in subprocess traces (LSPEC_SUBPROCESS_TRACE)


def _empty_subprocess():
    return {
        "files": 0,
        "records": 0,
        "malformed": 0,
        "schema_mismatch": 0,
        "partial": 0,
        "errors": [],
        "wall_s": 0.0,
        "by_kind": {},
        "by_call_site": {},
        "by_executable": {},
    }


def parse_subprocess_dir(path):
    """Parse every ``lspec-subprocess-*.jsonl`` file in a span directory.

    ``processes`` is the number of trace files, so every observed process is
    counted once.  A malformed line, a wrong schema, a missing field, an
    unreadable file, or a final line without its newline marks the trace
    incomplete; none of them are dropped silently.  The parser never infers a
    process that did not write a record (for example the real Git behind a
    Windows launcher).
    """
    out = _empty_subprocess()
    out["processes"] = 0
    if not path:
        out["errors"].append("no subprocess trace directory")
        return out
    directory = Path(path)
    if not directory.is_dir():
        out["errors"].append("missing subprocess trace directory")
        return out
    for trace in sorted(directory.glob(SUBPROCESS_FILE_GLOB)):
        out["files"] += 1
        out["processes"] += 1
        try:
            text = trace.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            out["errors"].append("cannot read %s: %s" % (trace.name, exc))
            continue
        if text and not text.endswith("\n"):
            out["partial"] += 1
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                out["malformed"] += 1
                continue
            if not isinstance(record, dict):
                out["malformed"] += 1
                continue
            if record.get("schema") != SUBPROCESS_SCHEMA:
                out["schema_mismatch"] += 1
                continue
            if any(field not in record for field in SUBPROCESS_REQUIRED):
                out["malformed"] += 1
                continue
            out["records"] += 1
            try:
                wall = float(record.get("wall_seconds") or 0.0)
            except (TypeError, ValueError):
                wall = 0.0
            wall = max(0.0, wall)
            out["wall_s"] += wall
            kind = str(record.get("kind") or "unresolved")
            bucket = out["by_kind"].setdefault(kind, {"records": 0, "wall_s": 0.0})
            bucket["records"] += 1
            bucket["wall_s"] += wall
            call_file = record.get("call_file")
            call_function = record.get("call_function")
            call_line = record.get("call_line")
            key = "%s:%s:%s" % (call_file, call_function, call_line)
            site = out["by_call_site"].setdefault(
                key,
                {
                    "call_file": call_file,
                    "call_function": call_function,
                    "call_line": call_line,
                    "records": 0,
                    "wall_s": 0.0,
                },
            )
            site["records"] += 1
            site["wall_s"] += wall
            resolved = record.get("resolved")
            exe = str(resolved) if resolved else "(unresolved)"
            bucket = out["by_executable"].setdefault(exe, {"records": 0, "wall_s": 0.0})
            bucket["records"] += 1
            bucket["wall_s"] += wall
    return out


def sanitize_subprocess(parsed, roots):
    """The path-free view of one span's subprocess aggregate."""
    out = {
        "files": parsed["files"],
        "processes": parsed.get("processes", parsed["files"]),
        "records": parsed["records"],
        "malformed": parsed["malformed"],
        "schema_mismatch": parsed["schema_mismatch"],
        "partial": parsed["partial"],
        "errors": [sanitize_text(e, roots) for e in parsed["errors"]],
        "wall_s": round(parsed["wall_s"], 6),
        "by_kind": {
            kind: {
                "records": bucket["records"],
                "wall_s": round(bucket["wall_s"], 6),
            }
            for kind, bucket in sorted(parsed["by_kind"].items())
        },
        "by_call_site": [
            {
                "call_file": site["call_file"],
                "call_function": site["call_function"],
                "call_line": site["call_line"],
                "records": site["records"],
                "wall_s": round(site["wall_s"], 6),
            }
            for site in sorted(
                parsed["by_call_site"].values(),
                key=lambda s: (-s["records"], str(s["call_file"]), str(s["call_line"])),
            )
        ],
        "by_executable": {
            sanitize_text(exe, roots): {
                "records": bucket["records"],
                "wall_s": round(bucket["wall_s"], 6),
            }
            for exe, bucket in sorted(parsed["by_executable"].items())
        },
        "launcher_records": parsed["by_kind"].get("git-launcher", {}).get("records", 0),
        "git_binary_records": parsed["by_kind"].get("git-binary", {}).get("records", 0),
    }
    return out


def span_subprocess_complete(kind, parsed):
    """A measured CLI span must have produced at least one real record."""
    clean = (
        not parsed["errors"]
        and parsed["malformed"] == 0
        and parsed["schema_mismatch"] == 0
        and parsed["partial"] == 0
    )
    if kind == "cli":
        return clean and parsed["files"] >= 1 and parsed["records"] >= 1
    return clean


def aggregate_subprocess(entries):
    """Sum sanitized per-span aggregates into one path-sanitized total."""
    total = _empty_subprocess()
    total["files"] = 0
    total["processes"] = 0
    for entry in entries:
        total["files"] += entry["files"]
        total["processes"] += entry["processes"]
        total["records"] += entry["records"]
        total["malformed"] += entry["malformed"]
        total["schema_mismatch"] += entry["schema_mismatch"]
        total["partial"] += entry["partial"]
        total["errors"].extend(entry["errors"])
        total["wall_s"] += entry["wall_s"]
        for kind, bucket in entry["by_kind"].items():
            agg = total["by_kind"].setdefault(kind, {"records": 0, "wall_s": 0.0})
            agg["records"] += bucket["records"]
            agg["wall_s"] += bucket["wall_s"]
        for site in entry["by_call_site"]:
            key = "%s:%s:%s" % (
                site["call_file"],
                site["call_function"],
                site["call_line"],
            )
            agg = total["by_call_site"].setdefault(
                key,
                {
                    "call_file": site["call_file"],
                    "call_function": site["call_function"],
                    "call_line": site["call_line"],
                    "records": 0,
                    "wall_s": 0.0,
                },
            )
            agg["records"] += site["records"]
            agg["wall_s"] += site["wall_s"]
        for exe, bucket in entry["by_executable"].items():
            agg = total["by_executable"].setdefault(exe, {"records": 0, "wall_s": 0.0})
            agg["records"] += bucket["records"]
            agg["wall_s"] += bucket["wall_s"]
    return total


# --------------------------------------------------------------------------
# output parsing and gate answers


def review_owed(text):
    """Return the owed count (int) from start/reconcile output; 0 means none."""
    if not text:
        return 0
    found = 0
    for match in REVIEW_OWED_RE.finditer(text):
        number, rest = match.group(1), match.group(2)
        if number is not None:
            found = max(found, int(number))
        elif rest is not None:
            word = rest.strip()
            if not word:
                continue
            count = re.match(r"(\d+)", word)
            if count:
                found = max(found, int(count.group(1)))
            elif not word.lower().startswith(("none", "0")):
                found = max(found, 1)
    return found


def following_id(path, probe):
    ids = ID_RE.findall(Path(path).read_text(encoding="utf-8", errors="replace"))
    if probe not in ids:
        raise ProbeError("read probe names an unknown id %r in %s" % (probe, path))
    index = ids.index(probe)
    if index + 1 >= len(ids):
        raise ProbeError("read probe names the last id %r in %s" % (probe, path))
    return ids[index + 1]


def answer_for(kind, shown, repo):
    """(argv tail, description) for one item, or raise on an unexpected shape."""
    if kind == "read":
        tail = ["--answer", "read-whole"]
        probe = READ_PROBE_RE.search(shown)
        if probe:
            file_match = READ_FILE_RE.search(shown)
            if not file_match:
                raise ProbeError("read probe names no file: %s" % shown[-300:])
            path = Path(repo) / file_match.group(1)
            tail += ["--ref", following_id(path, probe.group(1))]
        return tail
    if kind == "neighbor":
        return ["--answer", "holds"]
    if kind == "watched":
        return ["--answer", "none"]
    if kind == "decided":
        return ["--answer", "none"]
    if kind == "derived":
        if "--answer rechecked" in shown:
            return [
                "--answer",
                "rechecked",
                "--reason",
                "the existing line still holds against its cited source",
            ]
        if "--answer rederived" in shown:
            return ["--answer", "rederived"]
        return [
            "--answer",
            "unaffected",
            "--reason",
            "the existing line still holds against its cited source",
        ]
    if kind == "described":
        match = DESCRIBED_RE.search(shown)
        if not match:
            raise ProbeError("described item names no passage: %s" % shown[-300:])
        return [
            "--answer",
            "retained",
            "--ref",
            match.group(1),
            "--reason",
            "the fixture passage carries a design requirement no code owns",
        ]
    if kind == "cross-parent":
        return [
            "--answer",
            "holds",
            "--reason",
            "the claim and the motor rating agree in the candidate",
        ]
    if kind in (
        "disposition",
        "cause",
        "sealed",
        "removed",
        "confirm",
        "reseed",
        "import",
        "inherit",
        "claim",
    ):
        raise ProbeError(
            "unexpected %r item; the fixture changed shape without a probe update"
            % kind
        )
    raise ProbeError("unknown gate item kind %r" % kind)


def answer_all(runner, repo, role, label, limit=200):
    """Answer every open judgment item, one fresh process per call."""
    session = "probe-%s" % role
    answered = []
    for step in range(limit):
        shown = runner.cli(
            "%s-next-%d" % (label, step),
            role,
            repo,
            "reconcile",
            "--next",
            session=session,
        )
        token = TOKEN_RE.search(shown.stdout)
        if not token:
            if "no judgment items open" in shown.stdout:
                return answered
            raise ProbeError(
                "reconcile --next printed no token:\n%s" % shown.stdout[-1200:]
            )
        item = ITEM_RE.search(shown.stdout)
        if not item:
            raise ProbeError(
                "reconcile --next printed no item kind:\n%s" % shown.stdout[-1200:]
            )
        kind = item.group(1)
        tail = answer_for(kind, shown.stdout, repo)
        tick = runner.cli(
            "%s-tick-%d" % (label, step),
            role,
            repo,
            "reconcile",
            "--tick",
            token.group(1),
            *tail,
            session=session,
        )
        if "answered [" not in tick.stdout:
            raise ProbeError(
                "gate refused an answer to %r:\n%s" % (kind, tick.stdout[-1600:])
            )
        answered.append({"kind": kind, "answer": " ".join(tail)})
    raise ProbeError("checklist did not converge after %d answers" % limit)


# --------------------------------------------------------------------------
# commit and verification helpers


def commit_body(runner, repo, role, ref="HEAD"):
    rec = runner.git(
        "git-show-%s" % ref.replace("/", "-"),
        role,
        repo,
        "show",
        "-s",
        "--format=%B",
        ref,
        session="probe-%s" % role,
    )
    return rec.stdout


def commit_subject(runner, repo, role, ref="HEAD"):
    rec = runner.git(
        "git-subject-%s" % ref.replace("/", "-"),
        role,
        repo,
        "show",
        "-s",
        "--format=%s",
        ref,
        session="probe-%s" % role,
    )
    return rec.stdout.strip()


def require_gated(runner, repo, role, span_name, subject, trace_file):
    body = commit_body(runner, repo, role)
    if "Reconciled:" not in body:
        raise ProbeError(
            "%s commit carries no Reconciled trailer; hooks did not gate it" % span_name
        )
    if commit_subject(runner, repo, role) != subject:
        raise ProbeError(
            "%s commit subject is %r, expected %r"
            % (span_name, commit_subject(runner, repo, role), subject)
        )
    parsed = parse_trace2(trace_file)
    names = {h["name"] for h in parsed["hook_spans"]}
    if "pre-commit" not in names or "commit-msg" not in names:
        raise ProbeError(
            "%s commit did not run the pre-commit and commit-msg hooks: %s"
            % (span_name, sorted(names))
        )
    return parsed


def gated_commit(runner, repo, role, subject, label):
    first = runner.cli(
        "%s-reconcile" % label,
        role,
        repo,
        "reconcile",
        "--subject",
        subject,
        session="probe-%s" % role,
    )
    if first.rc not in (0, 1):
        raise ProbeError("%s reconcile failed:\n%s" % (label, first.stdout[-1600:]))
    answer_all(runner, repo, role, label)
    final = runner.cli(
        "%s-reconcile-final" % label,
        role,
        repo,
        "reconcile",
        session="probe-%s" % role,
    )
    if final.rc != 0:
        raise ProbeError(
            "%s has no receipt after answering:\n%s" % (label, final.stdout[-2000:])
        )
    commit = runner.git(
        "%s-commit" % label,
        role,
        repo,
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "--no-edit",
        session="probe-%s" % role,
    )
    if commit.rc != 0:
        raise ProbeError(
            "%s commit failed:\n%s" % (label, (commit.stdout + commit.stderr)[-2000:])
        )
    parsed = require_gated(runner, repo, role, label, subject, commit.trace_file)
    return commit, parsed


def ungated_commit(runner, repo, role, subject, label):
    hooks = empty_hooks_dir(repo)
    commit = runner.git(
        "%s-commit-ungated" % label,
        role,
        repo,
        "-c",
        "core.hooksPath=%s" % hooks,
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "--no-verify",
        "-m",
        subject,
        session="probe-%s" % role,
    )
    if commit.rc != 0:
        raise ProbeError(
            "%s ungated commit failed:\n%s"
            % (label, (commit.stdout + commit.stderr)[-2000:])
        )
    return commit


def short_sha(runner, repo, role, ref="HEAD"):
    rec = runner.git(
        "git-rev-%s" % ref.replace("/", "-"),
        role,
        repo,
        "rev-parse",
        "--short=12",
        ref,
        session="probe-%s" % role,
    )
    return rec.stdout.strip()


# --------------------------------------------------------------------------
# merge-history ladder


def normalize_sizes(value):
    """A sorted, explicit ladder of positive, distinct merge-history sizes."""
    if isinstance(value, (list, tuple)):
        tokens = [str(item) for item in value]
    else:
        text = str(value or "").strip()
        tokens = re.split(r"[,\s]+", text) if text else []
    sizes = []
    for token in tokens:
        if not token:
            continue
        if not re.fullmatch(r"\d+", token):
            raise ProbeError(
                "ladder sizes must be positive integers, not %r" % token, exit_code=2
            )
        size = int(token)
        if size < 1:
            raise ProbeError(
                "ladder sizes must be at least 1, not %d" % size, exit_code=2
            )
        if size in sizes:
            raise ProbeError("duplicate ladder size %d" % size, exit_code=2)
        sizes.append(size)
    if not sizes:
        raise ProbeError("no ladder sizes given", exit_code=2)
    return sorted(sizes)


def history_entry_ids(text):
    return sorted({int(m.group(1)) for m in HISTORY_ID_RE.finditer(text or "")})


def require_history_size(size):
    """A single-size run accepts zero or a positive merge-history size."""
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ProbeError(
            "history size must be a non-negative integer, not %r" % (size,),
            exit_code=2,
        )
    return size


def validate_history_manifest(merges, size):
    """Every historical merge is real: two parents, a receipt, hook spans."""
    errors = []
    if len(merges) != size:
        errors.append(
            "history manifest has %d merges, expected %d" % (len(merges), size)
        )
    for expected, merge in enumerate(merges, start=1):
        index = merge.get("index")
        if index != expected:
            errors.append("history merge index %r is out of order" % index)
        if merge.get("parents") != 2:
            errors.append(
                "history merge %s has %r parents, expected 2"
                % (index, merge.get("parents"))
            )
        if not merge.get("receipt"):
            errors.append("history merge %s carries no Reconciled trailer" % index)
        if not merge.get("side_receipt"):
            errors.append("history side commit %s carries no receipt" % index)
        for label, hooks in (
            ("merge", merge.get("hooks") or []),
            ("side", merge.get("side_hooks") or []),
        ):
            if "pre-commit" not in hooks or "commit-msg" not in hooks:
                errors.append(
                    "history %s commit %s lacks the pre-commit and commit-msg hooks: %s"
                    % (label, index, sorted(hooks))
                )
        if "history.html" not in (merge.get("files") or []):
            errors.append("history merge %s does not touch history.html" % index)
    return errors


def _append_history_entry(path, index):
    text = Path(path).read_text(encoding="utf-8")
    entry = 'id="hist-%d"' % index
    if entry in text:
        raise ProbeError("history entry %s already present" % entry)
    if "</ul>" not in text:
        raise ProbeError("history fixture has no merge log list")
    text = text.replace(
        "</ul>",
        '<li id="hist-%d">historical merge %d</li>\n</ul>' % (index, index),
        1,
    )
    Path(path).write_text(text, encoding="utf-8")


def build_history(runner, fixture, size, seed_commit):
    """Integrate SIZE real, gated two-parent merges into w3's branch.

    Every side commit and every merge commit runs the artifact's real gate and
    hooks, so the history is not fabricated.  Setup spans are tagged
    ``setup`` and excluded from measured totals; the raw traces and receipts
    stay in the evidence directory for audit.
    """
    fixture = Path(fixture)
    info = {
        "size": size,
        "count": 0,
        "merges": [],
        "errors": [],
        "setup_s": 0.0,
        "seed_commit": seed_commit,
        "tip_commit": None,
    }
    if size <= 0:
        info["tip_commit"] = seed_commit
        return info
    runner.set_phase("setup")
    began = time.perf_counter()
    w3 = fixture / "wt-w3"
    side = fixture / "wt-hist"
    try:
        start = runner.cli(
            "history-start", "history-O", w3, "start", session="history-O"
        )
        if start.rc != 0:
            raise ProbeError(
                "history start failed:\n%s" % (start.stdout + start.stderr)[-1600:]
            )
        for index in range(1, size + 1):
            branch = "hist-%d" % index
            if side.exists():
                raise ProbeError("history worktree already exists: %s" % side)
            added = runner.git(
                "history-%d-worktree-add" % index,
                "history-side",
                fixture,
                "worktree",
                "add",
                "-q",
                "-b",
                branch,
                "wt-hist",
                "w3",
                session="history-side",
            )
            if added.rc != 0:
                raise ProbeError(
                    "history worktree add failed:\n%s"
                    % (added.stdout + added.stderr)[-1600:]
                )
            side_start = runner.cli(
                "history-%d-side-start" % index,
                "history-side",
                side,
                "start",
                session="history-side",
            )
            if side_start.rc != 0:
                raise ProbeError(
                    "history side start failed:\n%s"
                    % (side_start.stdout + side_start.stderr)[-1600:]
                )
            _append_history_entry(side / "history.html", index)
            staged = runner.git(
                "history-%d-side-add" % index,
                "history-side",
                side,
                "add",
                "--",
                "history.html",
                session="history-side",
            )
            if staged.rc != 0:
                raise ProbeError("history side add failed")
            _side_commit, side_parsed = gated_commit(
                runner,
                side,
                "history-side",
                "docs: history %d" % index,
                "history-%d-side" % index,
            )
            side_sha = short_sha(runner, side, "history-side")
            side_body = commit_body(runner, side, "history-side")
            side_subject = commit_subject(runner, side, "history-side")
            side_hooks = [h["name"] for h in side_parsed["hook_spans"]]
            removed = runner.git(
                "history-%d-worktree-remove" % index,
                "history-side",
                fixture,
                "worktree",
                "remove",
                "--force",
                str(side),
                session="history-side",
            )
            if removed.rc != 0:
                raise ProbeError(
                    "history worktree remove failed:\n%s"
                    % (removed.stdout + removed.stderr)[-1600:]
                )
            prepared = runner.git(
                "history-%d-merge-prepare" % index,
                "history-O",
                w3,
                "merge",
                "--no-commit",
                "--no-ff",
                branch,
                session="history-O",
            )
            if prepared.rc != 0:
                raise ProbeError(
                    "history merge prepare failed:\n%s"
                    % (prepared.stdout + prepared.stderr)[-1600:]
                )
            _merge_commit, merge_parsed = gated_commit(
                runner,
                w3,
                "history-O",
                "docs: merge history %d" % index,
                "history-%d-merge" % index,
            )
            merge_sha = short_sha(runner, w3, "history-O")
            parents = runner.git(
                "history-%d-parents" % index,
                "history-O",
                w3,
                "rev-list",
                "--parents",
                "-n",
                "1",
                "HEAD",
                session="history-O",
            ).stdout.split()
            body = commit_body(runner, w3, "history-O")
            files = runner.git(
                "history-%d-files" % index,
                "history-O",
                w3,
                "diff",
                "--name-only",
                "HEAD^1",
                "HEAD",
                session="history-O",
            ).stdout.split()
            info["merges"].append(
                {
                    "index": index,
                    "side_commit": side_sha,
                    "merge_commit": merge_sha,
                    "parents": max(0, len(parents) - 1),
                    "receipt": "Reconciled:" in body,
                    "hooks": [h["name"] for h in merge_parsed["hook_spans"]],
                    "files": files,
                    "entry": "hist-%d" % index,
                    "subject": commit_subject(runner, w3, "history-O"),
                    "side_receipt": "Reconciled:" in side_body,
                    "side_hooks": side_hooks,
                    "side_subject": side_subject,
                }
            )
        finished = runner.cli(
            "history-finish", "history-O", w3, "finish", session="history-O"
        )
        if finished.rc != 0:
            raise ProbeError(
                "history finish failed:\n%s"
                % (finished.stdout + finished.stderr)[-1600:]
            )
        counted = runner.git(
            "history-count",
            "history-O",
            w3,
            "rev-list",
            "--merges",
            "--count",
            "%s..w3" % seed_commit,
            session="history-O",
        ).stdout.strip()
        info["count"] = int(counted or 0)
        info["tip_commit"] = short_sha(runner, w3, "history-O")
    except Exception as exc:  # noqa: BLE001 - captured into evidence, then checked
        info["errors"].append(str(exc))
    finally:
        info["setup_s"] = time.perf_counter() - began
        runner.set_phase("measure")
    errors = validate_history_manifest(info["merges"], size)
    if info["count"] != size:
        errors.append("history merge count is %d, expected %d" % (info["count"], size))
    info["errors"].extend(errors)
    return info


def write_history_manifest(evidence, history):
    path = Path(evidence) / "history-manifest.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(history, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


# --------------------------------------------------------------------------
# the replay


def worker(runner, repo, role, started):
    """One worker: start, edit, gate, commit. w2 stays ungated by design."""
    t0 = time.perf_counter()
    start = runner.cli(
        "%s-start" % role, role, repo, "start", session="probe-%s" % role
    )
    if start.rc != 0:
        raise ProbeError(
            "%s start failed:\n%s" % (role, (start.stdout + start.stderr)[-1600:])
        )
    if role == "w1":
        path, old, new = repo / "main.html", "This design needs", "This design requires"
    elif role == "w2":
        path, old, new = repo / "motor.html", "120 kW", "125 kW"
    else:
        path, old, new = repo / "notes.txt", None, "third worker\n"
    if old is None:
        path.write_text(new, encoding="utf-8")
    else:
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise ProbeError("%s fixture text missing %r" % (role, old))
        path.write_text(text.replace(old, new, 1), encoding="utf-8")
    add = runner.git(
        "%s-add" % role,
        role,
        repo,
        "add",
        "--",
        str(path.name),
        session="probe-%s" % role,
    )
    if add.rc != 0:
        raise ProbeError("%s git add failed" % role)
    subject = "docs: %s" % role
    reconcile = runner.cli(
        "%s-reconcile" % role,
        role,
        repo,
        "reconcile",
        "--subject",
        subject,
        session="probe-%s" % role,
    )
    if reconcile.rc not in (0, 1):
        raise ProbeError("%s reconcile failed:\n%s" % (role, reconcile.stdout[-1600:]))
    gated = False
    hook_names = []
    if role == "w2":
        # The replay's premise: w2 changes the target without recording the
        # dependent's review, so O inherits it.  Record the question, then
        # commit outside the gate.
        if (
            "review obligation main.html#claim" not in reconcile.stdout
            or "neighbor" not in reconcile.stdout
        ):
            raise ProbeError(
                "w2's gate did not surface the owed neighbor question:\n%s"
                % reconcile.stdout[-2000:]
            )
        commit = ungated_commit(runner, repo, role, subject, role)
    else:
        answer_all(runner, repo, role, role)
        final = runner.cli(
            "%s-reconcile-final" % role,
            role,
            repo,
            "reconcile",
            session="probe-%s" % role,
        )
        if final.rc != 0:
            raise ProbeError(
                "%s has no receipt after answering:\n%s" % (role, final.stdout[-2000:])
            )
        commit = runner.git(
            "%s-commit" % role,
            role,
            repo,
            "-c",
            "user.email=bench@local",
            "-c",
            "user.name=bench",
            "commit",
            "--no-edit",
            session="probe-%s" % role,
        )
        if commit.rc != 0:
            raise ProbeError(
                "%s commit failed:\n%s"
                % (role, (commit.stdout + commit.stderr)[-2000:])
            )
        parsed = require_gated(runner, repo, role, role, subject, commit.trace_file)
        hook_names = [h["name"] for h in parsed["hook_spans"]]
        gated = True
    ended = time.perf_counter()
    return {
        "role": role,
        "start_s": start.wall_s,
        "reconcile_s": reconcile.wall_s,
        "commit_s": commit.wall_s,
        "span_s": ended - t0,
        "t_start": t0 - started,
        "t_end": ended - started,
        "commit": short_sha(runner, repo, role),
        "gated": gated,
        "hooks": hook_names,
        "rc": commit.rc,
    }


def orchestrator(runner, repo, workers, started):
    t0 = time.perf_counter()
    start = runner.cli("o-start", "O", repo, "start", session="probe-O")
    if start.rc != 0:
        raise ProbeError("O start failed:\n%s" % (start.stdout + start.stderr)[-1600:])
    merge1 = runner.git(
        "o-merge-w1", "O", repo, "merge", "--ff-only", "w1", session="probe-O"
    )
    if merge1.rc != 0:
        raise ProbeError(
            "O merge w1 failed:\n%s" % (merge1.stdout + merge1.stderr)[-1600:]
        )
    merge2 = runner.git(
        "o-merge-w2-prepare",
        "O",
        repo,
        "merge",
        "--no-commit",
        "--no-ff",
        "w2",
        session="probe-O",
    )
    if merge2.rc != 0:
        raise ProbeError(
            "O merge w2 failed:\n%s" % (merge2.stdout + merge2.stderr)[-1600:]
        )
    observed = runner.cli(
        "o-merge-w2-reconcile",
        "O",
        repo,
        "reconcile",
        "--subject",
        "docs: merge w2",
        session="probe-O",
    )
    if observed.rc not in (0, 1):
        raise ProbeError("O merge w2 reconcile failed:\n%s" % observed.stdout[-1600:])
    # Preserve the replay's ungated merge so the owed review survives.
    ungated_commit(runner, repo, "O", "docs: merge w2", "o-merge-w2")
    merge3_attempt = runner.git(
        "o-merge-w3-attempt",
        "O",
        repo,
        "merge",
        "--no-commit",
        "--no-ff",
        "w3",
        session="probe-O",
    )
    if merge3_attempt.rc != 0:
        raise ProbeError(
            "O merge w3 attempt failed:\n%s"
            % (merge3_attempt.stdout + merge3_attempt.stderr)[-1600:]
        )
    owed = runner.cli("o-start-review-owed", "O", repo, "start", session="probe-O")
    if owed.rc != 0:
        raise ProbeError(
            "O start with owed review exited %d:\n%s"
            % (owed.rc, (owed.stdout + owed.stderr)[-2000:])
        )
    owed_count = review_owed(owed.stdout)
    if owed_count < 1:
        raise ProbeError(
            "owed review was not reproduced after the ungated w2 merge:\n%s"
            % owed.stdout[-2000:]
        )
    abort = runner.git(
        "o-merge-abort", "O", repo, "merge", "--abort", session="probe-O"
    )
    if abort.rc != 0:
        raise ProbeError("O merge abort failed")
    review = runner.cli(
        "o-review",
        "O",
        repo,
        "review",
        "main.html#claim",
        "-m",
        "125 kW remains sufficient for the design",
        session="probe-O",
    )
    if review.rc != 0:
        answer_all(runner, repo, "O", "o-review")
        review = runner.cli(
            "o-review-retry",
            "O",
            repo,
            "review",
            "main.html#claim",
            "-m",
            "125 kW remains sufficient for the design",
            session="probe-O",
        )
    if review.rc != 0:
        raise ProbeError(
            "review did not commit:\n%s" % (review.stdout + review.stderr)[-2000:]
        )
    review_subject = commit_subject(runner, repo, "O")
    if not review_subject.startswith("review:"):
        raise ProbeError("O's review commit subject is %r" % review_subject)
    merge3 = runner.git(
        "o-merge-w3-prepare",
        "O",
        repo,
        "merge",
        "--no-commit",
        "--no-ff",
        "w3",
        session="probe-O",
    )
    if merge3.rc != 0:
        raise ProbeError(
            "O merge w3 failed:\n%s" % (merge3.stdout + merge3.stderr)[-1600:]
        )
    final_reconcile = runner.cli(
        "o-merge-w3-reconcile",
        "O",
        repo,
        "reconcile",
        "--subject",
        "docs: merge w3",
        session="probe-O",
    )
    if final_reconcile.rc not in (0, 1):
        raise ProbeError(
            "O merge w3 reconcile failed:\n%s" % final_reconcile.stdout[-1600:]
        )
    answer_all(runner, repo, "O", "o-merge-w3")
    receipt = runner.cli(
        "o-merge-w3-reconcile-final", "O", repo, "reconcile", session="probe-O"
    )
    if receipt.rc != 0:
        raise ProbeError("O final merge has no receipt:\n%s" % receipt.stdout[-2000:])
    commit3 = runner.git(
        "o-merge-w3-commit",
        "O",
        repo,
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "--no-edit",
        session="probe-O",
    )
    if commit3.rc != 0:
        raise ProbeError(
            "O final merge commit failed:\n%s"
            % (commit3.stdout + commit3.stderr)[-2000:]
        )
    parsed = require_gated(
        runner, repo, "O", "o-merge-w3", "docs: merge w3", commit3.trace_file
    )
    final_start = runner.cli("o-start-final", "O", repo, "start", session="probe-O")
    if final_start.rc != 0:
        raise ProbeError(
            "O final start exited %d:\n%s"
            % (final_start.rc, (final_start.stdout + final_start.stderr)[-2000:])
        )
    final_owed = review_owed(final_start.stdout)
    status = runner.git(
        "o-status-final", "O", repo, "status", "--porcelain=v1", session="probe-O"
    )
    finish = runner.cli("o-finish", "O", repo, "finish", session="probe-O")
    if finish.rc != 0:
        raise ProbeError(
            "O finish failed:\n%s" % (finish.stdout + finish.stderr)[-2000:]
        )
    handoff = read_repo_state(repo, "handoff.json")
    handoff_head = handoff.get("head")
    if not isinstance(handoff_head, str) or not handoff_head:
        raise ProbeError("O finish recorded no handoff head")
    handoff_floor = handoff.get("floor") or handoff_head
    resume = runner.cli(
        "o-start-resume",
        "O",
        repo,
        "start",
        "--resume",
        handoff_head,
        session="probe-O",
    )
    if resume.rc != 0:
        raise ProbeError(
            "O start --resume exited %d:\n%s"
            % (resume.rc, (resume.stdout + resume.stderr)[-2000:])
        )
    try:
        resumed_request = read_repo_state(repo, "request.json")
    except ProbeError:
        resumed_request = {}
    resumed_floor = resumed_request.get("floor")
    floor_carried = resume_floor_carried(handoff, resumed_request)
    parents = runner.git(
        "o-final-parents",
        "O",
        repo,
        "rev-list",
        "--parents",
        "-n",
        "1",
        "HEAD",
        session="probe-O",
    ).stdout.split()
    ended = time.perf_counter()
    return {
        "start_s": start.wall_s,
        "merge_w1_s": merge1.wall_s,
        "merge_w2_s": merge2.wall_s,
        "merge_w2_reconcile_s": observed.wall_s,
        "owed_review_observed": owed_count,
        "review_s": review.wall_s,
        "review_commit": short_sha(runner, repo, "O", "HEAD~1"),
        "merge_w3_s": merge3.wall_s,
        "final_commit": short_sha(runner, repo, "O"),
        "final_parents": len(parents) - 1,
        "hooks": [h["name"] for h in parsed["hook_spans"]],
        "finish_s": finish.wall_s,
        "handoff_head": handoff_head,
        "handoff_floor": handoff_floor,
        "resume_s": resume.wall_s,
        "resume_floor": resumed_floor,
        "resume_floor_carried": floor_carried,
        "final_review_owed": final_owed,
        "final_clean": not status.stdout.strip(),
        "span_s": ended - t0,
        "t_start": t0 - started,
        "t_end": ended - started,
    }


# --------------------------------------------------------------------------
# evidence and summary


def _span_entries(records, runner, roots):
    entries = []
    totals = {
        "spans": 0,
        "cli_spans": 0,
        "git_spans": 0,
        "git_processes": 0,
        "git_children": 0,
        "hook_children": 0,
        "hook_wall_s": 0.0,
        "network": [],
    }
    subprocess_entries = []
    for rec in records:
        parsed = parse_trace2(rec.trace_file)
        subprocess_dir = getattr(rec, "subprocess_dir", None)
        if subprocess_dir:
            raw_subprocess = parse_subprocess_dir(subprocess_dir)
        else:
            raw_subprocess = _empty_subprocess()
            raw_subprocess["processes"] = 0
        subprocess = sanitize_subprocess(raw_subprocess, roots)
        subprocess["complete"] = span_subprocess_complete(rec.kind, raw_subprocess)
        entries.append(
            {
                "name": rec.name,
                "kind": rec.kind,
                "role": rec.role,
                "phase": getattr(rec, "phase", "measure"),
                "cwd": sanitize_text(rec.cwd, roots),
                "argv": sanitize_argv(rec.argv, roots),
                "rc": rec.rc,
                "wall_s": round(rec.wall_s, 6),
                "trace2": sanitize_text(
                    os.path.relpath(rec.trace_file, runner.evidence), roots
                ),
                "subprocess_dir": (
                    sanitize_text(
                        os.path.relpath(subprocess_dir, runner.evidence), roots
                    )
                    if subprocess_dir
                    else None
                ),
                "git_processes": parsed["git_processes"],
                "git_children": parsed["git_children"],
                "hook_children": parsed["hook_children"],
                "hook_spans": [
                    {
                        "name": h["name"],
                        "duration_s": (
                            round(h["duration_s"], 6)
                            if h["duration_s"] is not None
                            else None
                        ),
                    }
                    for h in parsed["hook_spans"]
                ],
                "max_sid_depth": parsed["max_sid_depth"],
                "network": [sanitize_argv(argv, roots) for argv in parsed["network"]],
                "subprocess": subprocess,
            }
        )
        totals["spans"] += 1
        totals["cli_spans"] += 1 if rec.kind == "cli" else 0
        totals["git_spans"] += 1 if rec.kind == "git" else 0
        totals["git_processes"] += parsed["git_processes"]
        totals["git_children"] += parsed["git_children"]
        totals["hook_children"] += parsed["hook_children"]
        totals["hook_wall_s"] += sum(
            h["duration_s"] or 0.0 for h in parsed["hook_spans"]
        )
        totals["network"].extend(
            sanitize_argv(argv, roots) for argv in parsed["network"]
        )
        subprocess_entries.append(subprocess)
    return entries, totals, subprocess_entries


def _subprocess_totals(entries):
    aggregate = aggregate_subprocess(entries)
    return {
        "subprocess_files": aggregate["files"],
        "subprocess_processes": aggregate["processes"],
        "subprocess_records": aggregate["records"],
        "subprocess_malformed": aggregate["malformed"],
        "subprocess_schema_mismatch": aggregate["schema_mismatch"],
        "subprocess_partial": aggregate["partial"],
        "subprocess_errors": aggregate["errors"],
        "subprocess_wall_s": round(aggregate["wall_s"], 6),
        "subprocess_by_kind": {
            kind: {
                "records": bucket["records"],
                "wall_s": round(bucket["wall_s"], 6),
            }
            for kind, bucket in sorted(aggregate["by_kind"].items())
        },
        "subprocess_by_call_site": [
            {
                "call_file": site["call_file"],
                "call_function": site["call_function"],
                "call_line": site["call_line"],
                "records": site["records"],
                "wall_s": round(site["wall_s"], 6),
            }
            for site in sorted(
                aggregate["by_call_site"].values(),
                key=lambda s: (-s["records"], str(s["call_file"]), str(s["call_line"])),
            )
        ],
        "subprocess_by_executable": {
            exe: {
                "records": bucket["records"],
                "wall_s": round(bucket["wall_s"], 6),
            }
            for exe, bucket in sorted(aggregate["by_executable"].items())
        },
        "subprocess_launcher_records": aggregate["by_kind"]
        .get("git-launcher", {})
        .get("records", 0),
        "subprocess_git_binary_records": aggregate["by_kind"]
        .get("git-binary", {})
        .get("records", 0),
        "subprocess_complete": all(e["complete"] for e in entries),
    }


def windows_limitation(mode, commit=None, platform_name=None):
    """The Windows limitation for the run that actually happened.

    A local run must not claim a Windows measurement; a remote run must name
    its own artifact and host instead of repeating a historical notice.
    """
    if mode in ("remote-exec", "windows-ssh"):
        return (
            "%s this run measured Windows over SSH at artifact %s on %s; raw "
            "trace2, subprocess traces and logs were copied back. One run per "
            "size; no scaling law or confidence interval is claimed."
            % (
                WINDOWS_LIMITATION_PREFIX,
                commit or "unknown",
                platform_name or "the remote host",
            )
        )
    return (
        "%s none in this run; this local run measured Linux only, so it makes "
        "no Windows claim. The Windows-over-SSH wrapper is unit-tested at the "
        "command boundary." % WINDOWS_LIMITATION_PREFIX
    )


def is_windows_limitation(line):
    """True for the generated line and for the inherited stale sentence."""
    text = str(line)
    return text.startswith(WINDOWS_LIMITATION_PREFIX) or (
        "makes no new Windows measurement" in text
    )


def summarize(
    runner,
    src_info,
    fixture_info,
    workers,
    o_info,
    checks,
    error=None,
    history=None,
    mode="local",
):
    roots = [
        ("<evidence>", str(runner.evidence)),
        ("<fixture>", str(runner.fixture)),
        ("<LSPEC_SRC>", str(src_info["path"])),
        ("<python>", str(runner.python)),
        ("<home>", str(Path.home())),
    ]
    measured = [
        rec for rec in runner.records if getattr(rec, "phase", "measure") != "setup"
    ]
    setup = [
        rec for rec in runner.records if getattr(rec, "phase", "measure") == "setup"
    ]
    spans, totals, subprocess_entries = _span_entries(measured, runner, roots)
    setup_spans, setup_totals, setup_subprocess = _span_entries(setup, runner, roots)
    totals.update(_subprocess_totals(subprocess_entries))
    checks = dict(checks)
    checks["no_network"] = not totals["network"]
    checks["subprocess_traces_complete"] = totals["subprocess_complete"]
    history = history or {
        "size": 0,
        "count": 0,
        "merges": [],
        "errors": [],
        "setup_s": 0.0,
        "seed_commit": None,
        "tip_commit": None,
    }
    history_size = int(history.get("size") or 0)
    history_section = {
        "size": history_size,
        "count": int(history.get("count") or 0),
        "setup_s": round(float(history.get("setup_s") or 0.0), 6),
        "seed_commit": history.get("seed_commit"),
        "tip_commit": history.get("tip_commit"),
        "errors": [sanitize_text(e, roots) for e in history.get("errors") or []],
        "merges": [
            {
                "index": merge.get("index"),
                "side_commit": merge.get("side_commit"),
                "merge_commit": merge.get("merge_commit"),
                "parents": merge.get("parents"),
                "receipt": merge.get("receipt"),
                "hooks": sorted(merge.get("hooks") or []),
                "files": merge.get("files") or [],
                "entry": merge.get("entry"),
                "subject": merge.get("subject"),
                "side_receipt": merge.get("side_receipt"),
                "side_hooks": sorted(merge.get("side_hooks") or []),
                "side_subject": merge.get("side_subject"),
            }
            for merge in history.get("merges") or []
        ],
    }
    history_section["valid"] = not history_section["errors"] and (
        history_section["count"] == history_size
    )
    if history_size > 0:
        checks["history_valid"] = history_section["valid"]
    overall = error is None and all(bool(v) for v in checks.values())
    limitations = [
        "The bench-carried tool lacks announce/claim/board; this probe does not copy live-spec's tool. The fixture uses the LSPEC_SRC tool, and the probe deliberately does not use announce or claims.",
        "w2's branch commit and O's w2 merge are intentionally ungated, mirroring live-spec's ParallelCandidateErrors replay, so the owed review survives to O; every other measured commit runs through the real hooks.",
        "GIT_TRACE2_EVENT records git processes and git-visible hook children, not Python or shell internals; wall time covers the fresh CLI process.",
        "LSPEC_SUBPROCESS_TRACE records the subprocess each traced CLI or hook process actually started. A record names the process that ran (on Windows the PATH git.exe is a launcher), not a grandchild it re-executes; the real Git behind a launcher is not inferred from a record and is covered instead by GIT_TRACE2_EVENT.",
        "Historical merge setup is excluded from measured spans. Each historical merge is a real gated two-parent merge with a receipt and hook spans, audited in history-manifest.json and the setup traces; only the number of such merges and their history.html entries vary across ladder sizes.",
        windows_limitation(mode, src_info.get("commit"), platform.platform()),
        "Subprocess tracing is off by default in live-spec; it is enabled only inside this probe's measured and setup spans, and a setup or write failure is ignored by the artifact and reported here as an incomplete trace.",
        "No model sessions and no network during measured operations: no remotes, no tracking imports, LSPEC_NO_WARM and LSPEC_NO_VERSION set.",
    ]
    return {
        "probe": {
            "name": "native-process-probe",
            "version": PROBE_VERSION,
            "generated_at": now_utc(),
            "mode": "local",
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "git": _plain(["git", "--version"], check=False).stdout.strip(),
        },
        "artifact_under_test": {
            "path": "<LSPEC_SRC>",
            "commit": src_info["commit"],
            "lspec_py_sha256": src_info["lspec_py_sha256"],
            "main_html_sha256": src_info["main_html_sha256"],
            "has_announce": src_info["has_announce"],
            "has_claim": src_info["has_claim"],
            "has_board": src_info["has_board"],
            "has_subprocess_trace": src_info.get("has_subprocess_trace", False),
        },
        "fixture": {
            "path": "<fixture>",
            "base_commit": fixture_info["base_commit"],
            "seed_commit": fixture_info.get("seed_commit"),
            "branches": fixture_info["branches"],
            "worktrees": {r: "<fixture>/wt-%s" % r for r in WORKER_BRANCHES},
        },
        "history": history_section,
        "setup": {
            "setup_s": round(float(history.get("setup_s") or 0.0), 6),
            "spans": setup_spans,
            "totals": {
                **setup_totals,
                "hook_wall_s": round(setup_totals["hook_wall_s"], 6),
                **_subprocess_totals(setup_subprocess),
            },
        },
        "workers": workers,
        "orchestrator": o_info,
        "spans": spans,
        "totals": {
            **totals,
            "hook_wall_s": round(totals["hook_wall_s"], 6),
        },
        "checks": checks,
        "overall_pass": overall,
        "error": sanitize_text(error, roots) if error else None,
        "limitations": limitations,
    }


def write_summary(evidence, summary):
    path = Path(evidence) / "summary.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


# --------------------------------------------------------------------------
# local run


def run_local(args, mode="local-linux", allow_temp=False, history_size=0):
    history_size = require_history_size(history_size)
    src = Path(args.lspec_src).resolve()
    evidence = validate_evidence_dir(
        args.evidence, [Path.cwd(), src], allow_temp=allow_temp
    )
    evidence.mkdir(parents=True, exist_ok=True)
    src_info = validate_src(src)
    if not src_info.get("has_subprocess_trace"):
        raise ProbeError(
            "the artifact under test does not implement LSPEC_SUBPROCESS_TRACE; "
            "this probe requires the opt-in subprocess trace",
            exit_code=2,
        )
    run = evidence / "run"
    if run.exists():
        shutil.rmtree(run)
    run.mkdir(parents=True)
    fixture = write_fixture(run / "fixture", src)
    seed_commit = _plain(
        ["git", "-C", str(fixture), "rev-parse", "HEAD"]
    ).stdout.strip()
    runner = Runner(
        fixture,
        evidence,
        python=sys.executable,
        main_name=args.main_name,
        timeout=args.timeout,
    )
    checks = {}
    workers = {}
    o_info = {}
    error = None
    error_code = 1
    measured_wall_s = None
    final_hashes = {}
    runner.set_phase("setup")
    history = {
        "size": history_size,
        "count": 0,
        "merges": [],
        "errors": [],
        "setup_s": 0.0,
        "seed_commit": seed_commit,
        "tip_commit": None,
    }
    try:
        check = runner.cli("fixture-check", "setup", fixture, "check")
        if check.rc != 0 or "PASS" not in check.stdout:
            raise ProbeError(
                "fixture is not green:\n%s" % (check.stdout + check.stderr)[-2000:],
                exit_code=2,
            )
        checks["fixture_green"] = True
        subprocess_probe = parse_subprocess_dir(check.subprocess_dir)
        if subprocess_probe["records"] < 1 or not span_subprocess_complete(
            "cli", subprocess_probe
        ):
            raise ProbeError(
                "LSPEC_SUBPROCESS_TRACE produced no usable records for the "
                "fixture check; the subprocess trace is unavailable",
                exit_code=2,
            )
        checks["subprocess_available"] = True
        trace_probe = runner.git("trace2-available", "setup", fixture, "--version")
        if parse_trace2(trace_probe.trace_file)["git_processes"] < 1:
            raise ProbeError(
                "GIT_TRACE2_EVENT produced no git events; trace2 is unavailable",
                exit_code=2,
            )
        checks["trace2_available"] = True
        history = build_history(runner, fixture, history_size, seed_commit)
        if history_size > 0 and history["errors"]:
            raise ProbeError(
                "historical merge setup failed: " + "; ".join(history["errors"])
            )
        runner.set_phase("measure")
        started = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures = {
                role: pool.submit(
                    worker, runner, fixture / ("wt-%s" % role), role, started
                )
                for role in WORKER_BRANCHES
            }
            failures = []
            for role, future in futures.items():
                try:
                    workers[role] = future.result()
                except Exception as exc:  # noqa: BLE001 - collected and re-raised
                    failures.append("%s: %s" % (role, exc))
            if failures:
                raise ProbeError("worker failure: " + "; ".join(failures))
        o_info = orchestrator(runner, fixture, workers, started)
        measured_wall_s = time.perf_counter() - started
        contents = {
            "main": (fixture / "main.html").read_text(encoding="utf-8"),
            "motor": (fixture / "motor.html").read_text(encoding="utf-8"),
            "notes": (fixture / "notes.txt").read_text(encoding="utf-8"),
            "history": (fixture / "history.html").read_text(encoding="utf-8"),
        }
        checks["worker_commits"] = all(w["rc"] == 0 for w in workers.values())
        checks["w1_w3_gated"] = all(
            workers[r]["gated"] and workers[r]["hooks"] for r in ("w1", "w3")
        )
        checks["w2_ungated_by_design"] = not workers["w2"]["gated"]
        checks["review_ordering_preserved"] = (
            o_info.get("owed_review_observed", 0) >= 1
            and o_info.get("final_review_owed", 1) == 0
        )
        checks["final_commit_gated"] = bool(o_info.get("hooks")) and (
            "pre-commit" in o_info["hooks"] and "commit-msg" in o_info["hooks"]
        )
        checks["final_merge_has_two_parents"] = o_info.get("final_parents") == 2
        checks["final_contents"] = (
            "This design requires" in contents["main"]
            and "125 kW" in contents["motor"]
            and contents["notes"] == "third worker\n"
        )
        expected_entries = list(range(1, history_size + 1))
        checks["history_entries"] = (
            history_entry_ids(contents["history"]) == expected_entries
        )
        checks["final_clean"] = (
            bool(o_info.get("final_clean")) and o_info.get("final_review_owed", 1) == 0
        )
        checks["resume_floor_carried"] = bool(o_info.get("resume_floor_carried"))
        final_hashes = {
            "main": sha256_file(fixture / "main.html"),
            "motor": sha256_file(fixture / "motor.html"),
            "notes": sha256_file(fixture / "notes.txt"),
        }
        base = _plain(["git", "-C", str(fixture), "rev-parse", "HEAD"]).stdout.strip()
    except Exception as exc:  # noqa: BLE001 - evidence must be written either way
        error = str(exc)
        error_code = getattr(exc, "exit_code", 1)
        base = None
    checks["start_spans_clean"] = start_spans_ok(
        [rec for rec in runner.records if getattr(rec, "phase", "measure") != "setup"]
    )
    fixture_info = {
        "base_commit": base,
        "seed_commit": seed_commit,
        "branches": {
            BASE_BRANCH: base,
            **{role: workers.get(role, {}).get("commit") for role in WORKER_BRANCHES},
        },
    }
    summary = summarize(
        runner,
        src_info,
        fixture_info,
        workers,
        o_info,
        checks,
        error=error,
        history=history,
        mode=mode,
    )
    summary["probe"]["mode"] = mode
    summary["probe"]["history_size"] = history_size
    summary["measured_wall_s"] = (
        round(measured_wall_s, 6) if measured_wall_s is not None else None
    )
    summary["final_content_sha256"] = final_hashes
    write_history_manifest(evidence, history)
    write_summary(evidence, summary)
    if error:
        raise ProbeError(error, exit_code=error_code)
    return summary


# --------------------------------------------------------------------------
# merge-history ladder


def size_rollup(summary, size):
    """The per-size view the ladder summary preserves."""
    history = summary.get("history") or {}
    totals = summary.get("totals") or {}
    return {
        "history_size": int(history.get("size") or size),
        "history_merges": int(history.get("count") or 0),
        "history_setup_s": round(float(history.get("setup_s") or 0.0), 6),
        "measured_wall_s": summary.get("measured_wall_s"),
        "git_processes": totals.get("git_processes", 0),
        "git_children": totals.get("git_children", 0),
        "hook_children": totals.get("hook_children", 0),
        "hook_wall_s": totals.get("hook_wall_s", 0.0),
        "subprocess_records": totals.get("subprocess_records", 0),
        "subprocess_processes": totals.get("subprocess_processes", 0),
        "subprocess_wall_s": totals.get("subprocess_wall_s", 0.0),
        "subprocess_by_kind": totals.get("subprocess_by_kind", {}),
        "subprocess_complete": bool(totals.get("subprocess_complete")),
        "final_content_sha256": summary.get("final_content_sha256") or {},
        "overall_pass": bool(summary.get("overall_pass")),
        "error": summary.get("error"),
        "evidence": "sizes/%d" % size,
    }


def ladder_summary(summaries, sizes):
    """Validate that every size ran, matched its history depth, and replayed
    the same measured final contents.  Any mismatch fails the ladder."""
    rollups = {
        str(size): size_rollup(summaries.get(size) or {}, size) for size in sizes
    }
    hashes = [rollup["final_content_sha256"] for rollup in rollups.values()]
    final_equivalent = (
        bool(hashes) and all(hashes) and all(hashes[0] == other for other in hashes)
    )
    checks = {
        "requested_sizes_run": sorted(int(k) for k in summaries) == list(sizes),
        "all_sizes_passed": all(r["overall_pass"] for r in rollups.values()),
        "history_sizes_match": all(
            r["history_merges"] == r["history_size"] == int(size)
            for size, r in rollups.items()
        ),
        "final_replay_equivalent": final_equivalent,
        "subprocess_complete": all(r["subprocess_complete"] for r in rollups.values()),
    }
    return {
        "ladder": {
            "name": "native-process-probe-ladder",
            "version": PROBE_VERSION,
            "generated_at": now_utc(),
            "mode": "local-linux",
            "sizes": list(sizes),
            "platform": platform.platform(),
            "python": sys.version.split()[0],
            "git": _plain(["git", "--version"], check=False).stdout.strip(),
        },
        "sizes": rollups,
        "checks": checks,
        "overall_pass": all(bool(v) for v in checks.values()),
        "limitations": [
            "Each size runs a fresh fixture whose measured worker/O replay is the same; only the number of real gated historical merges on w3's branch, and their history.html entries, varies.",
            "Historical merge setup is excluded from measured spans and reported as history_setup_s; the measured wall is measured_wall_s.",
            "Per-size evidence lives under sizes/<N>/; the ladder summary is path-sanitized, and raw traces and logs keep their paths.",
            "No model session, VM, network, or paid benchmark runs during the ladder.",
        ],
    }


def write_ladder(evidence, ladder):
    path = Path(evidence) / "ladder.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(ladder, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return path


def run_ladder(args, sizes):
    """Run one fresh single-size probe per merge-history size."""
    evidence = validate_evidence_dir(
        args.evidence, [Path.cwd(), Path(args.lspec_src)], allow_temp=False
    )
    evidence.mkdir(parents=True, exist_ok=True)
    sizes_dir = evidence / "sizes"
    roots = [
        ("<evidence>", str(evidence)),
        ("<LSPEC_SRC>", str(Path(args.lspec_src).resolve())),
        ("<home>", str(Path.home())),
    ]
    summaries = {}
    failures = []
    for size in sizes:
        size_evidence = sizes_dir / str(size)
        if size_evidence.exists():
            raise ProbeError(
                "ladder size evidence already exists: %s" % size_evidence,
                exit_code=2,
            )
        size_evidence.mkdir(parents=True)
        child = argparse.Namespace(**vars(args))
        child.evidence = str(size_evidence)
        child.ladder = False
        try:
            summaries[size] = run_local(
                child, mode=args.mode, allow_temp=False, history_size=size
            )
        except ProbeError as exc:
            failures.append("size %d: %s" % (size, exc))
            path = size_evidence / "summary.json"
            if path.is_file():
                summaries[size] = json.loads(path.read_text(encoding="utf-8"))
            else:
                summaries[size] = {
                    "history": {"size": size, "count": 0, "setup_s": 0.0},
                    "totals": {},
                    "final_content_sha256": {},
                    "overall_pass": False,
                    "error": sanitize_text(str(exc), roots),
                }
        except Exception as exc:  # noqa: BLE001 - keep evidence and fail closed
            failures.append("size %d: %s" % (size, exc))
            summaries[size] = {
                "history": {"size": size, "count": 0, "setup_s": 0.0},
                "totals": {},
                "final_content_sha256": {},
                "overall_pass": False,
                "error": sanitize_text(str(exc), roots),
            }
    ladder = ladder_summary(summaries, sizes)
    ladder["ladder"]["mode"] = args.mode
    if failures:
        ladder["failures"] = [sanitize_text(f, roots) for f in failures]
    write_ladder(evidence, ladder)
    if failures or not ladder["overall_pass"]:
        raise ProbeError(
            "ladder failed: "
            + ("; ".join(failures) if failures else "invalid ladder result"),
            exit_code=1,
        )
    return ladder


# --------------------------------------------------------------------------
# windows over ssh


def _ssh_target(args):
    if not args.ssh_host:
        raise ProbeError("--ssh-host is required for --mode windows-ssh", exit_code=2)
    target = args.ssh_host
    if args.ssh_user:
        target = "%s@%s" % (args.ssh_user, args.ssh_host)
    return target


def _remote_spec(args, path):
    """A scp remote path: user@host:C:/... ; backslashes are normalized."""
    return "%s:%s" % (_ssh_target(args), str(path).replace("\\", "/"))


def _ssh_base(args):
    argv = ["ssh"]
    if args.ssh_port:
        argv += ["-p", str(args.ssh_port)]
    if args.ssh_identity:
        argv += ["-i", str(args.ssh_identity)]
    argv += ["-o", "BatchMode=yes"]
    for option in args.ssh_option or []:
        argv += ["-o", option]
    return argv + [_ssh_target(args)]


def ssh_command(args, remote_command):
    return _ssh_base(args) + [remote_command]


def scp_command(args, source, destination, direction="upload", recursive=False):
    """Build an scp command with an explicit transfer direction.

    upload:   local SOURCE -> user@host:DESTINATION
    download: user@host:SOURCE -> local DESTINATION
    """
    if direction not in ("upload", "download"):
        raise ProbeError(
            "scp direction must be 'upload' or 'download', not %r" % direction,
            exit_code=2,
        )
    argv = ["scp"]
    if recursive:
        argv += ["-r"]
    if args.ssh_port:
        argv += ["-P", str(args.ssh_port)]
    if args.ssh_identity:
        argv += ["-i", str(args.ssh_identity)]
    argv += ["-o", "BatchMode=yes"]
    for option in args.ssh_option or []:
        argv += ["-o", option]
    if direction == "upload":
        return argv + [str(source), _remote_spec(args, destination)]
    return argv + [_remote_spec(args, source), str(destination)]


def _shell_name(shell):
    return str(shell or "bash").replace("\\", "/").rsplit("/", 1)[-1].lower()


def _shell_kind(args):
    name = _shell_name(args.remote_shell)
    if name in ("bash", "sh"):
        return "posix"
    if name in ("cmd", "cmd.exe"):
        return "windows"
    raise ProbeError(
        "unsupported --remote-shell %r; use bash/sh (POSIX) or cmd/cmd.exe"
        % args.remote_shell,
        exit_code=2,
    )


def shell_command(args, parts):
    """Quote PARTS for the selected remote shell."""
    parts = [str(part) for part in parts]
    if _shell_kind(args) == "posix":
        text = " ".join(shlex.quote(part) for part in parts)
        return "%s -lc %s" % (args.remote_shell, shlex.quote(text))
    return "%s /c %s" % (args.remote_shell, subprocess.list2cmdline(parts))


def remote_mkdir_command(args, path):
    if _shell_kind(args) == "posix":
        return shell_command(args, ["mkdir", "-p", path])
    return shell_command(args, ["if", "not", "exist", path, "mkdir", path])


def remote_failure_text(result):
    """Both streams, so a shell banner cannot hide the probe's stdout."""
    chunks = []
    if result.stdout and result.stdout.strip():
        chunks.append("stdout:\n" + result.stdout.strip()[-2500:])
    if result.stderr and result.stderr.strip():
        chunks.append("stderr:\n" + result.stderr.strip()[-1500:])
    return "\n".join(chunks) or "(no output)"


def _remote_join(args, *parts):
    """Join a remote evidence path without losing a Windows drive letter."""
    base = str(args.remote_evidence).replace("\\", "/").rstrip("/")
    return "/".join([base] + [str(part).strip("/") for part in parts])


def _scp_download(args, remote, local, recursive=False):
    result = subprocess.run(
        scp_command(args, remote, local, direction="download", recursive=recursive),
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return False, remote_failure_text(result)
    return True, ""


def copy_remote_evidence(args, local_evidence):
    """Copy summary, trace2, subprocess traces and logs back, including after
    a failed run.

    Returns ``(copied, errors)``. Callers decide whether a missing artifact is
    fatal: on success all four are required; on failure the attempt is made
    so the remote cause is not lost with the remote host.
    """
    local_evidence = Path(local_evidence)
    items = (
        (
            "summary",
            _remote_join(args, "summary.json"),
            local_evidence / "summary.json",
            False,
        ),
        (
            "trace2",
            _remote_join(args, "trace2"),
            local_evidence / "trace2-remote",
            True,
        ),
        (
            "subprocess",
            _remote_join(args, "subprocess"),
            local_evidence / "subprocess-remote",
            True,
        ),
        ("logs", _remote_join(args, "logs"), local_evidence / "logs-remote", True),
    )
    copied = []
    errors = []
    for label, remote, local, recursive in items:
        if local.is_dir():
            shutil.rmtree(local)
        elif local.exists():
            local.unlink()
        ok, err = _scp_download(args, remote, local, recursive=recursive)
        if ok:
            copied.append(label)
        else:
            errors.append("%s (%s): %s" % (label, remote, err))
    return copied, errors


def remote_command(args):
    remote_script = args.remote_script or (
        str(Path(args.remote_root or ".").as_posix()) + "/native_process_probe.py"
    )
    remote_main = args.main_name
    parts = [
        args.remote_python,
        remote_script,
        "--remote-run",
        "--lspec-src",
        args.remote_lspec_src,
        "--evidence",
        args.remote_evidence,
        "--main-name",
        remote_main,
        "--history-size",
        str(getattr(args, "history_size", 0)),
    ]
    return shell_command(args, parts)


def run_windows_ssh(args):
    if getattr(args, "ladder", False):
        raise ProbeError(
            "--ladder is local-only; run each size as a separate windows-ssh "
            "single-size probe",
            exit_code=2,
        )
    if not args.remote_lspec_src:
        raise ProbeError(
            "--remote-lspec-src is required for --mode windows-ssh", exit_code=2
        )
    if not args.remote_evidence:
        raise ProbeError(
            "--remote-evidence is required for --mode windows-ssh", exit_code=2
        )
    if is_temp_path(args.remote_evidence):
        raise ProbeError(
            "--remote-evidence must be persistent, not a temp path", exit_code=2
        )
    _shell_kind(args)  # refuse an unsupported shell before uploading anything
    local_evidence = validate_evidence_dir(
        args.evidence, [Path.cwd()], allow_temp=False
    )
    local_evidence.mkdir(parents=True, exist_ok=True)
    remote_root = args.remote_root or "."
    remote_script = args.remote_script or (
        str(Path(remote_root).as_posix()) + "/native_process_probe.py"
    )
    if not args.no_upload:
        mkdir = ssh_command(args, remote_mkdir_command(args, remote_root))
        subprocess.run(mkdir, check=True)
        subprocess.run(
            scp_command(
                args,
                Path(__file__).resolve(),
                remote_script,
                direction="upload",
            ),
            check=True,
        )
    result = subprocess.run(
        ssh_command(args, remote_command(args)),
        capture_output=True,
        text=True,
        timeout=args.timeout * 20,
    )
    (local_evidence / "remote-run.out").write_text(result.stdout, encoding="utf-8")
    (local_evidence / "remote-run.err").write_text(result.stderr, encoding="utf-8")
    copied, copy_errors = copy_remote_evidence(args, local_evidence)
    if result.returncode != 0:
        note = "copied: %s" % (", ".join(copied) or "none")
        if copy_errors:
            note += "; copy errors: " + "; ".join(copy_errors)
        raise ProbeError(
            "remote probe failed (rc %d):\n%s\nremote evidence: %s"
            % (result.returncode, remote_failure_text(result), note)
        )
    if copy_errors:
        raise ProbeError(
            "remote probe passed but evidence copy failed:\n" + "\n".join(copy_errors)
        )
    summary = json.loads((local_evidence / "summary.json").read_text(encoding="utf-8"))
    summary["probe"]["mode"] = "windows-ssh"
    summary["probe"]["platform_remote"] = summary["probe"].get("platform")
    commit = (summary.get("artifact_under_test") or {}).get("commit")
    platform_remote = summary["probe"].get("platform_remote") or summary["probe"].get(
        "platform"
    )
    summary["limitations"] = [
        line
        for line in summary.get("limitations", [])
        if not is_windows_limitation(line)
    ]
    summary["limitations"].append(
        windows_limitation("windows-ssh", commit, platform_remote)
    )
    write_summary(local_evidence, summary)
    return summary


# --------------------------------------------------------------------------
# cli


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="native_process_probe.py",
        description="Bench-local GIT_TRACE2_EVENT process/timing probe.",
    )
    parser.add_argument(
        "--mode", choices=("local-linux", "windows-ssh"), default="local-linux"
    )
    parser.add_argument(
        "--lspec-src",
        default=os.environ.get("LSPEC_SRC") or str(HERE.parent / "live-spec"),
        help="clean live-spec checkout under test (local mode)",
    )
    parser.add_argument(
        "--evidence", required=True, help="persistent evidence directory"
    )
    parser.add_argument("--main-name", default=DEFAULT_MAIN)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument(
        "--history-size",
        type=int,
        default=0,
        help="historical two-parent merges in the fixture before the measured "
        "replay (0 for the focused single-size replay)",
    )
    parser.add_argument(
        "--ladder",
        action="store_true",
        help="run the merge-history ladder: fresh fixtures at each --ladder-sizes size",
    )
    parser.add_argument(
        "--ladder-sizes",
        default=",".join(str(size) for size in LADDER_SIZES),
        help="comma- or space-separated merge-history sizes for --ladder",
    )
    parser.add_argument("--remote-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--remote-lspec-src")
    parser.add_argument("--remote-evidence")
    parser.add_argument("--remote-root")
    parser.add_argument("--remote-script")
    parser.add_argument("--remote-python", default="python")
    parser.add_argument("--remote-shell", default="bash")
    parser.add_argument("--ssh-host")
    parser.add_argument("--ssh-user")
    parser.add_argument("--ssh-port", default="22")
    parser.add_argument("--ssh-identity")
    parser.add_argument("--ssh-option", action="append", default=[])
    parser.add_argument("--no-upload", action="store_true")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.remote_run:
            summary = run_local(
                args,
                mode="remote-exec",
                allow_temp=False,
                history_size=args.history_size,
            )
        elif args.mode == "windows-ssh":
            summary = run_windows_ssh(args)
        elif args.ladder:
            summary = run_ladder(args, normalize_sizes(args.ladder_sizes))
        else:
            summary = run_local(
                args,
                mode="local-linux",
                allow_temp=False,
                history_size=args.history_size,
            )
    except ProbeError as exc:
        print("native_process_probe: %s" % exc, file=sys.stderr)
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - fail closed with a message
        print("native_process_probe: %s" % exc, file=sys.stderr)
        return 1
    for key, ok in sorted(summary.get("checks", {}).items()):
        print("%-32s %s" % (key, "PASS" if ok else "FAIL"))
    print("overall_pass                     %s" % summary.get("overall_pass"))
    return 0 if summary.get("overall_pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
