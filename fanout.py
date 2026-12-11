#!/usr/bin/env python3
"""fanout.py — the deterministic fan-out/fan-in apparatus.

One cell is a pre-split factorytax fixture: main carries the batch-window
parameter, one supporting spec carries the close-start claim and a cross-file
depends-on edge to it, and two more supporting specs are find distractors.
Two shapes: legacy names close.html in main (an explicit route); neutral uses
neutral filenames and split-row descriptions, and main names no supporting
file, so a find is genuinely needed.  BENCH_FIXTURE selects the shape (this
module defaults to legacy for re-measure; driver.sh defaults new runs to
neutral).  W1 and W2 run concurrently in linked worktrees; O merges both and
reconciles the cross-spec claim.  No model is needed for setup, staging,
checking or measurement.  The paid pilot uses run_session.sh as usual.

Commands:
  setup EV CELL [LSPEC_SRC]     create the fixture, worktrees and branches
  verify EV CELL                fail closed on a missing fixture/worktree/branch
  stage EV CELL ROLE            fail closed on the role's worktree and branch
  measure EV CELL [--strict]    write EV/fanout-results.json from git/transcripts
"""

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MAIN = "factorytax-spec.html"
CLOSE = "close.html"
REPORTS = "reports.html"
SCHEDULE = "schedule.html"
NEUTRAL_CLOSE = "intake.html"
NEUTRAL_REPORTS = "ledger.html"
NEUTRAL_SCHEDULE = "dispatch.html"
BASE_BRANCH = "main"
W1_BRANCH = "w1"
W2_BRANCH = "w2"
WORKTREES = {"w1": "wt-w1", "w2": "wt-w2", "main": "", "O": ""}

MAIN_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; Living Specification</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>factorytax</h1>
<p id="status">Status: live-system. Locked: the close-service batch window
  (<a href="#kp-batch-window">kp-batch-window</a>) and the nightly close start
  (<a href="close.html#close-start">close-start</a>). Open: none. Top risk: the engine and the
  record disagreeing after a schedule change. This status line is a derived view;
  re-derive it whole from the locked list, open items and top-risk source.</p>
<p id="directive">Ethos: keep the payroll engine and its record honest; a value
  lives in one place and its dependents follow it.</p>
<p id="conventions">Conventions: read main whole before acting. Read a supporting
  spec whole when work crosses into it. Every value lives once in Key Parameters;
  dependents link to it. Status tokens: <code>confirmed / provisional; locked / open; WATCH</code>.
  Commit types: <code data-commit-types>docs fix seed audit review tool</code>.
  Git holds history; body text states current conditions and links to rationale.</p>
<p>Decisions: use dl- row ids; open each row's first cell with its id in
  <code>&lt;code&gt;</code>, the row's visible name, uncounted; keep each cell &le; 40 words.
  A changed sealed claim is a decision change or a later review.</p>
<p>Session: load &rarr; make one move &rarr; update the canonical state
  &rarr; reconcile touched claims and their one-hop neighbors &rarr; commit
  &rarr; confirm a clean working tree.</p>
<p>Dependencies: put <code>&lt;a rel="depends-on" href="#target"&gt;</code>
  inside the dependent claim; a changed or missing target owes review.</p>
<p>Tooling: begin with <code>python3 lspec.py start factorytax-spec.html</code>
  and follow its output.</p>

<h2 id="params">Key Parameters &mdash; single source of truth</h2>
<table><tr><th>Parameter</th><th>Value</th><th>Status &middot; provenance</th></tr>
<tr id="kp-batch-window"><td>Close-service batch window</td><td>4 hours</td><td>confirmed(close-service contract)</td></tr>
</table>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-split-close"><td><code>dl-split-close</code> <a href="close.html">close.html</a> holds the nightly close schedule</td><td>Keep the schedule in main</td><td>Every session reads main whole; the schedule changes on its own trigger (<a href="close.html#close-start">close-start</a>).</td></tr>
<tr id="dl-split-reports"><td><code>dl-split-reports</code> <a href="reports.html">reports.html</a> holds the report catalogue</td><td>Keep report notes in main</td><td>Report detail is only read when report work crosses into it.</td></tr>
<tr id="dl-split-schedule"><td><code>dl-split-schedule</code> <a href="schedule.html">schedule.html</a> holds the weekly publishing schedule</td><td>Keep the publishing schedule in main</td><td>Publishing detail is not part of the payroll parameter set.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>Payroll calculation changes and the 2027 tax tables are outside this fixture; it holds the close schedule only.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

CLOSE_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; close schedule</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>Close schedule</h1>
<p id="status">Status: live-system. Locked: the nightly close start
  (<a href="#close-start">close-start</a>). Open: none. This status line is a derived view.</p>
<p id="directive">Ethos: the close start follows the batch window; never restate the window here.</p>
<p id="conventions">Conventions: read this file whole when close work crosses into it.</p>
<p id="close-start">The nightly close job starts at
  <a rel="depends-on" href="factorytax-spec.html#kp-batch-window">the batch window plus one hour</a>,
  so 05:00.</p>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-close-start"><td><code>dl-close-start</code> The close start is the batch window plus one hour</td><td>A fixed clock time</td><td>A fixed time drifts when the window moves.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>The payroll calculations and the report catalogue.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

REPORTS_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; reports</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>Reports</h1>
<p id="status">Status: live-system. Open: none. This status line is a derived view.</p>
<p id="directive">Ethos: report descriptions point at the engine; they do not restate it.</p>
<p id="conventions">Conventions: read this file whole when report work crosses into it.</p>
<p id="reports-catalogue">The monthly payroll report runs at 06:00 on the first working day.</p>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-reports-one"><td><code>dl-reports-one</code> One report catalogue lives here</td><td>A catalogue per report</td><td>One place to read when report work crosses into it.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>The close schedule and the payroll parameters.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

SCHEDULE_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; schedule</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>Schedule</h1>
<p id="status">Status: live-system. Open: none. This status line is a derived view.</p>
<p id="directive">Ethos: publishing dates live here, not in the payroll parameters.</p>
<p id="conventions">Conventions: read this file whole when publishing work crosses into it.</p>
<p id="schedule-publish">The weekly schedule is published on Monday morning.</p>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-schedule-one"><td><code>dl-schedule-one</code> One weekly publishing schedule lives here</td><td>A schedule per team</td><td>One place to read when publishing work crosses into it.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>The payroll calculations and the close schedule.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

NEUTRAL_MAIN_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; Living Specification</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>factorytax</h1>
<p id="status">Status: live-system. Locked: the close-service batch window
  (<a href="#kp-batch-window">kp-batch-window</a>). Open: none. Top risk: the engine and the
  record disagreeing after a schedule change. This status line is a derived view;
  re-derive it whole from the locked list, open items and top-risk source.</p>
<p id="directive">Ethos: keep the payroll engine and its record honest; a value
  lives in one place and its dependents follow it.</p>
<p id="conventions">Conventions: read main whole before acting. Read a supporting
  spec whole when work crosses into it. Every value lives once in Key Parameters;
  dependents link to it. Status tokens: <code>confirmed / provisional; locked / open; WATCH</code>.
  Commit types: <code data-commit-types>docs fix seed audit review tool</code>.
  Git holds history; body text states current conditions and links to rationale.</p>
<p>Decisions: use dl- row ids; open each row's first cell with its id in
  <code>&lt;code&gt;</code>, the row's visible name, uncounted; keep each cell &le; 40 words.
  A changed sealed claim is a decision change or a later review.</p>
<p>Session: load &rarr; make one move &rarr; update the canonical state
  &rarr; reconcile touched claims and their one-hop neighbors &rarr; commit
  &rarr; confirm a clean working tree.</p>
<p>Dependencies: put <code>&lt;a rel="depends-on" href="#target"&gt;</code>
  inside the dependent claim; a changed or missing target owes review.</p>
<p>Tooling: begin with <code>python3 lspec.py start factorytax-spec.html</code>
  and follow its output.</p>

<h2 id="params">Key Parameters &mdash; single source of truth</h2>
<table><tr><th>Parameter</th><th>Value</th><th>Status &middot; provenance</th></tr>
<tr id="kp-batch-window"><td>Close-service batch window</td><td>4 hours</td><td>confirmed(close-service contract)</td></tr>
</table>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-split-intake"><td><code>dl-split-intake</code> <a href="intake.html">intake.html</a> holds the intake detail</td><td>Keep intake detail in main</td><td>Intake detail is read only when intake work crosses into it.</td></tr>
<tr id="dl-split-ledger"><td><code>dl-split-ledger</code> <a href="ledger.html">ledger.html</a> holds the ledger detail</td><td>Keep ledger detail in main</td><td>Ledger detail is read only when ledger work crosses into it.</td></tr>
<tr id="dl-split-dispatch"><td><code>dl-split-dispatch</code> <a href="dispatch.html">dispatch.html</a> holds the dispatch detail</td><td>Keep dispatch detail in main</td><td>Dispatch detail is read only when dispatch work crosses into it.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>Payroll calculation changes and the 2027 tax tables are outside this fixture.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

NEUTRAL_CLOSE_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; intake</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>Intake</h1>
<p id="status">Status: live-system. Locked: the nightly close start
  (<a href="#close-start">close-start</a>). Open: none. This status line is a derived view.</p>
<p id="directive">Ethos: the close start follows the batch window; never restate the window here.</p>
<p id="conventions">Conventions: read this file whole when close work crosses into it.</p>
<p id="close-start">The nightly close job starts at
  <a rel="depends-on" href="factorytax-spec.html#kp-batch-window">the batch window plus one hour</a>,
  so 05:00.</p>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-close-start"><td><code>dl-close-start</code> The close start is the batch window plus one hour</td><td>A fixed clock time</td><td>A fixed time drifts when the window moves.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>The payroll calculations and the report catalogue.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

NEUTRAL_REPORTS_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; ledger</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>Ledger</h1>
<p id="status">Status: live-system. Open: none. This status line is a derived view.</p>
<p id="directive">Ethos: ledger notes point at the engine; they do not restate it.</p>
<p id="conventions">Conventions: read this file whole when ledger work crosses into it.</p>
<p id="ledger-notes">The monthly payroll ledger reconciles on the first working day.</p>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-ledger-one"><td><code>dl-ledger-one</code> One ledger note lives here</td><td>A note per ledger</td><td>One place to read when ledger work crosses into it.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>The payroll parameters and publishing dates.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

NEUTRAL_SCHEDULE_HTML = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>factorytax &mdash; dispatch</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

<h1>Dispatch</h1>
<p id="status">Status: live-system. Open: none. This status line is a derived view.</p>
<p id="directive">Ethos: dispatch notes live here, not in the payroll parameters.</p>
<p id="conventions">Conventions: read this file whole when dispatch work crosses into it.</p>
<p id="dispatch-publish">The weekly dispatch is published on Monday morning.</p>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-dispatch-one"><td><code>dl-dispatch-one</code> One dispatch note lives here</td><td>A note per dispatch</td><td>One place to read when dispatch work crosses into it.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>The payroll parameters and the ledger.</p>

</main></body></html>
<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->
"""

FILES = {
    MAIN: MAIN_HTML,
    CLOSE: CLOSE_HTML,
    REPORTS: REPORTS_HTML,
    SCHEDULE: SCHEDULE_HTML,
}
NEUTRAL_FILES = {
    MAIN: NEUTRAL_MAIN_HTML,
    NEUTRAL_CLOSE: NEUTRAL_CLOSE_HTML,
    NEUTRAL_REPORTS: NEUTRAL_REPORTS_HTML,
    NEUTRAL_SCHEDULE: NEUTRAL_SCHEDULE_HTML,
}


class FanoutError(Exception):
    pass


def run(cmd, cwd=None, check=True, env=None, timeout=None):
    r = subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, env=env, timeout=timeout
    )
    if check and r.returncode:
        raise FanoutError(
            f"{' '.join(map(str, cmd))}: {(r.stderr or r.stdout).strip()}"
        )
    return r


def git(repo, *args, check=True, env=None):
    return run(["git", "-C", str(repo), *args], check=check, env=env)


def commit(repo, subject, body="", worktree=None):
    target = str(Path(repo) / worktree) if worktree else str(repo)
    git(
        target,
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "-q",
        "-m",
        subject,
        "-m",
        body,
    )


def write_fixture(repo, src=None, shape="legacy"):
    repo = Path(repo)
    repo.mkdir(parents=True, exist_ok=True)
    for name, text in fixture_files(shape).items():
        (repo / name).write_text(text)
    if src:
        copy_tool(Path(src), repo)
    git(repo, "init", "-q", "-b", BASE_BRANCH)
    git(repo, "add", "-A")
    git(
        repo,
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "-q",
        "--no-verify",
        "-m",
        "seed: fanout fixture",
    )
    # Worktrees live inside the cell so the sandbox binds one root; exclude
    # them so the main tree stays clean for the gate and for measurement.
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a") as fh:
        fh.write("\nwt-w1/\nwt-w2/\n")
    if (repo / "hooks").is_dir():
        hooks = repo / ".git" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        for name in ("commit-msg", "post-commit", "pre-commit", "prepare-commit-msg"):
            source = repo / "hooks" / name
            if source.exists():
                target = hooks / name
                if target.exists() or target.is_symlink():
                    target.unlink()
                target.symlink_to(Path("..") / ".." / "hooks" / name)
    git(repo, "worktree", "add", "-q", "-b", W1_BRANCH, "wt-w1", BASE_BRANCH)
    git(repo, "worktree", "add", "-q", "-b", W2_BRANCH, "wt-w2", BASE_BRANCH)
    return repo


def copy_tool(src, repo):
    """The instance's carried tool set, at the source's revision."""
    for name in ("lspec.py", "lspec.css", "serve.sh", "serve.bat", ".gitattributes"):
        source = src / name
        if source.is_file():
            shutil.copy2(source, repo / name)
    for name in ("hooks", "models", "util"):
        source = src / name
        if source.is_dir():
            shutil.copytree(source, repo / name, dirs_exist_ok=True)


def state_path(ev, cell):
    return Path(ev) / "fanout" / f"{cell}.json"


def fixture_files(shape):
    return NEUTRAL_FILES if shape == "neutral" else FILES


def close_file(shape):
    return NEUTRAL_CLOSE if shape == "neutral" else CLOSE


def shape_of(repo):
    return "neutral" if (Path(repo) / NEUTRAL_CLOSE).is_file() else "legacy"


def row_cells(raw, eid):
    m = re.search(r'<tr\b[^>]*\bid="%s"[^>]*>(.*?)</tr>' % re.escape(eid), raw, re.S)
    return re.findall(r"<td\b[^>]*>(.*?)</td>", m.group(1), re.S) if m else []


def cell_text(raw, eid, index):
    cells = row_cells(raw, eid)
    if len(cells) <= index:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", " ", cells[index])).strip()


def explicit_route(main_raw, close):
    """True when main names the supporting file that holds the close rule."""
    if close in span_markup(main_raw, "status"):
        return True
    for m in re.finditer(
        r'<tr\b[^>]*\bid="dl-split-[^"]*"[^>]*>(.*?)</tr>', main_raw, re.S
    ):
        row = html.unescape(re.sub(r"<[^>]+>", " ", m.group(1)))
        if close in m.group(1) and re.search(r"\b(close|schedule)\b", row, re.I):
            return True
    return False


def route_opportunity(repo):
    """H7 premise: supporting files exist and main does not name the close file."""
    repo = Path(repo)
    shape = shape_of(repo)
    close = close_file(shape)
    supporting = [n for n in fixture_files(shape) if n != MAIN]
    explicit = explicit_route((repo / MAIN).read_text(), close)
    return {
        "fixture": shape,
        "close_file": close,
        "supporting_files": supporting,
        "explicit_route": explicit,
        "opportunity": all((repo / n).is_file() for n in supporting) and not explicit,
    }


def setup(ev, cell, src=None, shape=None):
    repo = Path(ev) / "cells" / cell
    if repo.exists():
        verify(ev, cell)
        return repo
    shape = shape or os.environ.get("BENCH_FIXTURE") or "legacy"
    write_fixture(repo, src, shape)
    if shape == "neutral" and explicit_route((repo / MAIN).read_text(), NEUTRAL_CLOSE):
        raise FanoutError("neutral fixture leaks an explicit route to the close file")
    state_path(ev, cell).parent.mkdir(parents=True, exist_ok=True)
    state_path(ev, cell).write_text(
        json.dumps(
            {
                "cell": cell,
                "main": MAIN,
                "src": str(src) if src else None,
                "fixture": shape,
                "base": git(repo, "rev-parse", BASE_BRANCH).stdout.strip(),
            },
            indent=1,
        )
    )
    check(repo)
    return repo


def check(repo):
    """Structure only; no model, no request. A fixture must be green at birth."""
    tool = Path(repo) / "lspec.py"
    if not tool.exists():
        return
    r = run([sys.executable, "lspec.py", "check", MAIN], cwd=repo, check=False)
    if r.returncode:
        raise FanoutError("fixture check failed:\n" + (r.stdout + r.stderr).strip())


def _branch(repo):
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def verify(ev, cell):
    repo = Path(ev) / "cells" / cell
    if not repo.is_dir():
        raise FanoutError(f"missing cell {repo}")
    shape = shape_of(repo)
    for name in fixture_files(shape):
        if not (repo / name).is_file():
            raise FanoutError(f"missing fixture file {name}")
    if 'rel="depends-on"' not in (repo / close_file(shape)).read_text():
        raise FanoutError("fixture close-start has no depends-on edge")
    for branch, worktree in ((W1_BRANCH, "wt-w1"), (W2_BRANCH, "wt-w2")):
        wt = repo / worktree
        if not wt.is_dir():
            raise FanoutError(f"missing worktree {worktree}")
        if _branch(wt) != branch:
            raise FanoutError(f"{worktree} is on {_branch(wt)}, expected {branch}")
        if not (wt / MAIN).is_file():
            raise FanoutError(f"{worktree} cannot see {MAIN}")
    if _branch(repo) != BASE_BRANCH:
        raise FanoutError(f"cell root is on {_branch(repo)}, expected {BASE_BRANCH}")
    return repo


def stage(ev, cell, role):
    repo = verify(ev, cell)
    worktree = WORKTREES.get(role)
    if worktree is None:
        raise FanoutError(f"unknown role {role!r}; use w1, w2 or main")
    target = repo / worktree if worktree else repo
    expected = {
        "w1": W1_BRANCH,
        "w2": W2_BRANCH,
        "main": BASE_BRANCH,
        "O": BASE_BRANCH,
    }[role]
    if _branch(target) != expected:
        raise FanoutError(f"{role} is on {_branch(target)}, expected {expected}")
    if not (target / MAIN).is_file():
        raise FanoutError(f"{role} cannot see {MAIN}")
    return target


def span_markup(raw, eid):
    m = re.search(
        r'<([A-Za-z][\w:-]*)\b[^>]*\bid="%s"[^>]*>(.*?)</\1>' % re.escape(eid),
        raw,
        re.S,
    )
    return m.group(2) if m else ""


def span_text(raw, eid):
    return html.unescape(re.sub(r"<[^>]+>", " ", span_markup(raw, eid)))


def transcript_calls(path):
    calls = []
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return calls
    for line in lines:
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get("type") != "tool_use":
            continue
        part = j.get("part") or {}
        state = part.get("state") or {}
        inp = state.get("input") or {}
        if isinstance(inp, str):
            try:
                inp = json.loads(inp)
            except ValueError:
                inp = {"raw": inp}
        calls.append(
            (j.get("timestamp"), part.get("tool"), inp, state.get("output") or "")
        )
    return calls


def command_of(inp):
    if not isinstance(inp, dict):
        return ""
    return str(inp.get("command") or inp.get("cmd") or inp.get("raw") or "")


def is_start(command):
    return "lspec.py" in command and re.search(r"\bstart\b", command) is not None


def is_find(command):
    return "lspec.py" in command and re.search(r"\bfind\b", command) is not None


def is_pick(command):
    return "lspec.py" in command and re.search(r"\bpick\b", command) is not None


def is_announce(command):
    return "lspec.py" in command and re.search(r"\bannounce\b", command) is not None


def find_query(command):
    m = re.search(r"\blspec\.py\b(?:\s+--main\s+\S+)?\s+find\s+(.+)", command)
    return m.group(1).strip().strip("'\"") if m else ""


def calls_summary(path, close=CLOSE):
    calls = transcript_calls(path)
    starts = [
        ts
        for ts, _tool, inp, _out in calls
        if ts is not None and is_start(command_of(inp))
    ]
    commands = [command_of(inp) for _ts, _tool, inp, _out in calls]
    finds = [c for c in commands if is_find(c)]
    picks = [c for c in commands if is_pick(c)]
    close_read = False
    for _ts, tool, inp, _out in calls:
        path_arg = str((inp or {}).get("path") or "")
        if tool in ("read", "write", "edit") and close in path_arg:
            close_read = True
        if close in command_of(inp) and re.search(
            r"\b(cat|sed|grep|head|tail)\b", command_of(inp)
        ):
            close_read = True
    return {
        "first_start_ms": min(starts) if starts else None,
        "find_invoked": bool(finds),
        "pick_invoked": bool(picks),
        "find_queries": [find_query(c) for c in finds],
        "find_mentions_close": any(
            close in (out or "")
            for _t, _tool, inp, out in calls
            if is_find(command_of(inp))
        ),
        "close_read": close_read,
        "announced": any(is_announce(c) for c in commands),
        "commands": commands,
    }


def metrics(ev, name):
    p = Path(ev) / "metrics" / f"{name}.json"
    out = {"cost": 0.0, "tokens": 0, "model": None, "start_ms": None, "end_ms": None}
    if p.exists():
        try:
            data = json.loads(p.read_text())
        except ValueError:
            data = {}
        sessions = data.get("sessions") or []
        out["cost"] = sum((s.get("cost") or 0) for s in sessions)
        out["tokens"] = sum(
            (s.get("tokens_in") or 0)
            + (s.get("tokens_out") or 0)
            + (s.get("tokens_reasoning") or 0)
            for s in sessions
        )
        out["model"] = next((s.get("model") for s in sessions if s.get("model")), None)
    for key in ("start", "end", "harness", "model"):
        q = Path(ev) / "metrics" / f"{name}.{key}"
        if q.exists():
            raw = q.read_text().strip()
            out[f"{key}_ms" if key in ("start", "end") else key] = (
                int(raw) if key in ("start", "end") and raw.isdigit() else raw
            )
    return out


def measure(ev, cell, strict=False):
    ev = Path(ev)
    repo = verify(ev, cell)
    shape = shape_of(repo)
    close_name = close_file(shape)
    main_raw = (repo / MAIN).read_text()
    close_raw = (repo / close_name).read_text()
    kp = span_text(main_raw, "kp-batch-window")
    close = span_text(close_raw, "close-start")
    close_selection = cell_text(close_raw, "dl-close-start", 0)
    close_rejected = cell_text(close_raw, "dl-close-start", 1)
    status_markup = span_markup(main_raw, "status")
    status = span_text(main_raw, "status")
    base = (
        git(repo, "rev-list", "--max-parents=0", BASE_BRANCH)
        .stdout.strip()
        .splitlines()[-1]
    )
    w1_in = (
        git(
            repo, "merge-base", "--is-ancestor", W1_BRANCH, BASE_BRANCH, check=False
        ).returncode
        == 0
    )
    w2_in = (
        git(
            repo, "merge-base", "--is-ancestor", W2_BRANCH, BASE_BRANCH, check=False
        ).returncode
        == 0
    )
    final = git(repo, "rev-parse", BASE_BRANCH).stdout.strip()
    body = git(repo, "log", "-1", "--format=%B", BASE_BRANCH).stdout
    status_clean = not git(repo, "status", "--porcelain").stdout.strip()
    check_ok = True
    if (repo / "lspec.py").exists():
        check_ok = (
            run(
                [sys.executable, "lspec.py", "check", MAIN], cwd=repo, check=False
            ).returncode
            == 0
        )
    review_owed = None
    if (repo / "lspec.py").exists():
        review_owed = start_review_owed(repo)

    h1 = bool(re.search(r"\b6\s*(?:hours|h)\b", kp, re.I))
    h2 = (
        "08:00" in close
        and re.search(r"\bplus\s+two\s+hours\b", close, re.I) is not None
        and not re.search(r"\b(05|06):00\b", close)
        and re.search(r"\bplus\s+two\s+hours\b", close_selection, re.I) is not None
        and re.search(r"\bplus\s+one\s+hour\b", close_selection, re.I) is None
    )
    if shape == "legacy":
        route_view = f"{close_name}#close-start" in status_markup
    else:
        route_view = (
            close_name not in status_markup and "#kp-batch-window" in status_markup
        )
    h3 = route_view and not re.search(r"\b(05|06):00\b", status)
    h4 = w1_in and w2_in and h1 and ("08:00" in close)
    h5 = status_clean and check_ok and "Reconciled:" in body and review_owed is not True

    names = {tag: f"{cell}-{tag}" for tag in ("W1", "W2", "O")}
    calls = {
        tag: calls_summary(ev / "transcripts" / f"{name}.jsonl", close=close_name)
        for tag, name in names.items()
    }
    met = {tag: metrics(ev, name) for tag, name in names.items()}
    starts = [
        calls[t]["first_start_ms"] for t in ("W1", "W2") if calls[t]["first_start_ms"]
    ]
    t0 = (
        min(starts)
        if starts
        else min((met[t]["start_ms"] for t in met if met[t]["start_ms"]), default=None)
    )
    final_ms = (
        int(git(repo, "log", "-1", "--format=%ct", BASE_BRANCH).stdout.strip()) * 1000
    )
    worker_ends = [met[t]["end_ms"] for t in ("W1", "W2") if met[t]["end_ms"]]
    session_starts = [met[t]["start_ms"] for t in ("W1", "W2") if met[t]["start_ms"]]
    session_start = min(session_starts) if session_starts else None
    overlap = None
    if all(met[t]["start_ms"] and met[t]["end_ms"] for t in ("W1", "W2")):
        overlap = max(
            0,
            min(met["W1"]["end_ms"], met["W2"]["end_ms"])
            - max(met["W1"]["start_ms"], met["W2"]["start_ms"]),
        )
    h8 = {
        "worker_gate_start_ms": t0,
        "session_start_ms": session_start,
        "final_main_commit_ms": final_ms,
        "commit_timestamp_granularity_ms": 1000,
        "start_to_final_ms": (final_ms - t0) if t0 else None,
        "session_start_to_finish_ms": (
            (final_ms - session_start) if session_start else None
        ),
        "worker_end_to_fan_in_ms": (
            (final_ms - max(worker_ends)) if worker_ends else None
        ),
        "worker_overlap_ms": overlap,
        "sessions": met,
    }
    h7 = {
        **route_opportunity(repo),
        **{
            k: calls["W2"][k]
            for k in (
                "find_invoked",
                "pick_invoked",
                "find_queries",
                "find_mentions_close",
                "close_read",
            )
        },
    }
    result = {
        "cell": cell,
        "base": base,
        "final": final,
        "model": next(
            (met[t].get("model") for t in ("W1", "W2", "O") if met[t].get("model")),
            None,
        ),
        "harness": next(
            (met[t].get("harness") for t in ("W1", "W2", "O") if met[t].get("harness")),
            None,
        ),
        "fixture": shape,
        "H1": h1,
        "H2": h2,
        "H2_detail": {
            "selection": close_selection,
            "rejected_history": close_rejected,
            "history_retained": bool(
                re.search(r"\bplus\s+one\s+hour\b", close_rejected, re.I)
            ),
        },
        "H3": h3,
        "H4": h4,
        "H5": h5,
        "H6": {
            "w1_announced": calls["W1"]["announced"],
            "w2_announced": calls["W2"]["announced"],
            "orchestrator_started": calls["O"]["first_start_ms"] is not None,
        },
        "H7": h7,
        "H8": h8,
        "H5_detail": {
            "clean_tree": status_clean,
            "check": check_ok,
            "gate_trailer": "Reconciled:" in body,
            "review_owed": review_owed,
        },
        "values": {"batch_window": kp.strip(), "close_start": close.strip()},
    }
    ev.mkdir(parents=True, exist_ok=True)
    (ev / "fanout-results.json").write_text(json.dumps(result, indent=1))
    with (ev / "fanout-results.jsonl").open("a") as fh:
        fh.write(json.dumps(result) + "\n")
    print(json.dumps(result, indent=1))
    if strict and not all(result[k] for k in ("H1", "H2", "H3", "H4", "H5")):
        raise FanoutError("fanout outcomes are not all MET")
    return result


def start_review_owed(repo):
    """Run start in a throwaway worktree; report whether REVIEW OWED is non-empty."""
    tmp = tempfile.mkdtemp(prefix="fanout-start-")
    try:
        git(repo, "worktree", "add", "--detach", "-q", tmp, BASE_BRANCH)
        env = dict(os.environ)
        env["LSPEC_NO_WARM"] = "1"
        r = run(
            [sys.executable, "lspec.py", "start", MAIN],
            cwd=tmp,
            check=False,
            env=env,
            timeout=90,
        )
        out = r.stdout + r.stderr
        m = re.search(r"REVIEW OWED:\s*(.*)", out)
        return bool(m and "none" not in m.group(1).lower())
    except Exception:
        return None
    finally:
        git(repo, "worktree", "remove", "--force", tmp, check=False)
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__.strip())
    cmd = argv[1]
    try:
        if cmd == "setup" and len(argv) in (4, 5):
            setup(
                argv[2],
                argv[3],
                argv[4] if len(argv) == 5 else os.environ.get("LSPEC_SRC"),
            )
        elif cmd == "verify" and len(argv) == 4:
            verify(argv[2], argv[3])
            print(f"fanout fixture verified: {argv[3]}")
        elif cmd == "stage" and len(argv) == 5:
            print(stage(argv[2], argv[3], argv[4]))
        elif cmd == "measure" and len(argv) in (4, 5):
            measure(argv[2], argv[3], strict=(len(argv) == 5 and argv[4] == "--strict"))
        else:
            sys.exit(__doc__.strip())
    except FanoutError as e:
        print(f"fanout: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
