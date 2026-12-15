#!/usr/bin/env python3
"""trackday.py — the deterministic three-worker track-day fan-in apparatus.

One cell is a pre-split automotive collection (the AE86 track-day plan): main
carries the shared constants, twelve supporting specs cover tires/alignment,
brakes/fluid, cooling/gearing, two cross-scope derived claims, and four
neutral distractors.  Three workers edit disjoint scopes in linked worktrees;
the orchestrator merges the three branches and recomputes the cross-scope
arithmetic that no single worker could: the long-straight top speed (tire
circumference + final drive) and the brake pad margin (pad ceiling + that top
speed).  The fixture is byte-identical for every LSPEC_SRC; only the carried
tool differs, so the same collection runs against a clean baseline or the
current revision.

No model is needed for setup, staging, checking or measurement.  The paid
pilots use run_session.sh as usual; BENCH_DIRECT=1 swaps only the
orchestrator's brief (direct integration, no scratch-clone rehearsal) and
weakens no gate or review.

Commands:
  setup EV CELL [LSPEC_SRC]     create the fixture, worktrees and branches
  verify EV CELL                fail closed on a missing fixture/worktree/branch
  preflight EV CELL             verify plus emitted briefs match the run environment
  stage EV CELL ROLE            fail closed on the role's worktree and branch
  measure EV CELL [--strict]    write EV/trackday-results.json from git/transcripts
"""

import html
import json
import os
import re
import shutil
import sys
from pathlib import Path

import briefs
import fanout

MAIN = "trackday-spec.html"
SUPPORTING = (
    "tires.html",
    "alignment.html",
    "brakes.html",
    "fluid.html",
    "cooling.html",
    "gearing.html",
    "straight.html",
    "thermal.html",
    "weather.html",
    "logistics.html",
    "spares.html",
    "fuel.html",
)
DERIVED = ("straight.html", "thermal.html")
BASE_BRANCH = "main"
W1_BRANCH = "w1"
W2_BRANCH = "w2"
W3_BRANCH = "w3"
WORKTREES = {"w1": "wt-w1", "w2": "wt-w2", "w3": "wt-w3", "main": "", "O": ""}
BRANCHES = {
    "w1": W1_BRANCH,
    "w2": W2_BRANCH,
    "w3": W3_BRANCH,
    "main": BASE_BRANCH,
    "O": BASE_BRANCH,
}

# Pre-registered model of the track-day event.  The constants are the event's
# inputs; the functions are the arithmetic only the fan-in applies end to end.
REV_LIMIT = 7000.0
GEAR_5 = 0.78
TIRE_CIRC_NEW = 1841.0  # pi * (381 + 205) mm, 205/50R15
FINAL_DRIVE_NEW = 3.90
PAD_CEILING_NEW = 800.0
SPEED_COEFF = 0.0075
SPEED_BASE = 40.0


def top_speed(
    circ=TIRE_CIRC_NEW, final_drive=FINAL_DRIVE_NEW, rev=REV_LIMIT, gear5=GEAR_5
):
    """km/h at the limit in fifth: wheel rpm times circumference."""
    return rev / (gear5 * final_drive) * circ * 6e-5


def pad_margin(speed_kmh, pad_ceiling=PAD_CEILING_NEW):
    """Degrees C of headroom under the pad ceiling at a peak rotor temp."""
    return pad_ceiling - (SPEED_BASE + SPEED_COEFF * speed_kmh**2)


TOP_EXPECTED = top_speed()
MARGIN_EXPECTED = pad_margin(round(TOP_EXPECTED, 1))

FOOTER = "<!-- github.com/claybford/live-spec. Clayton Ford, 2026. MIT. -->"


def _doc(title, body):
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<title>AE86 track day &mdash; {title}</title>
<link rel="stylesheet" href="lspec.css">
</head><body><main>

{body}

</main></body></html>
{FOOTER}
"""


SPLIT_ROWS = [
    ("tires", "tires.html", "the tire set, pressures and circumference"),
    ("alignment", "alignment.html", "the camber and toe settings"),
    ("brakes", "brakes.html", "the pad compound and rotor measurements"),
    ("fluid", "fluid.html", "the brake fluid boiling points"),
    ("cooling", "cooling.html", "the radiator, cap and coolant"),
    ("gearing", "gearing.html", "the final drive and gear ratios"),
    ("straight", "straight.html", "the long-straight top speed"),
    ("thermal", "thermal.html", "the brake pad thermal margin"),
    ("weather", "weather.html", "the paddock weather forecast"),
    ("logistics", "logistics.html", "the arrival and session times"),
    ("spares", "spares.html", "the spares to pack"),
    ("fuel", "fuel.html", "the fuel plan"),
]
SPLIT_HTML = "\n".join(
    f'<tr id="dl-split-{stem}"><td><code>dl-split-{stem}</code> '
    f'<a href="{name}">{name}</a> holds {what}</td><td>Keep {what} in main</td>'
    f"<td>{what.capitalize()} is read only when that work crosses into it.</td></tr>"
    for stem, name, what in SPLIT_ROWS
)

MAIN_HTML = _doc(
    "Living Specification",
    f"""<h1>AE86 track day</h1>
<p id="status">Status: live-system. Locked: the street tire set
  (<a href="tires.html#tire-size">tire-size</a>), the street pad ceiling
  (<a href="brakes.html#pad-temp-ceiling">pad-temp-ceiling</a>), the stock final drive
  (<a href="gearing.html#final-drive">final-drive</a>), the long-straight top speed
  (<a href="straight.html#top-speed">top-speed</a>) and the brake pad margin
  (<a href="thermal.html#pad-margin">pad-margin</a>). Open: none. Top risk: one scope
  moving without the cross-scope arithmetic, leaving a stale dependent after a merge.
  This status line is a derived view; re-derive it whole from the locked list, open
  items and top-risk source.</p>
<p id="directive">Ethos: a value lives once in its owning spec; the cross-scope
  arithmetic reads those owners and never restates them.</p>
<p id="conventions">Conventions: read main whole before acting. Read a supporting
  spec whole when work crosses into it. Every value lives once in Key Parameters or
  its owning supporting spec; dependents link to it. Status tokens:
  <code>confirmed / provisional; locked / open; WATCH</code>.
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
<p>Tooling: begin with <code>python3 lspec.py start trackday-spec.html</code>
  and follow its output.</p>

<h2 id="params">Key Parameters &mdash; single source of truth</h2>
<table><tr><th>Parameter</th><th>Value</th><th>Status &middot; provenance</th></tr>
<tr id="kp-mass"><td>Track-day mass with driver</td><td>1080 kg</td><td>confirmed(bay scale)</td></tr>
<tr id="kp-rev-limit"><td>Engine rev limit</td><td>7000 rpm</td><td>confirmed(K24A2 ECU)</td></tr>
<tr id="kp-gear-5"><td>Fifth gear ratio</td><td>0.78</td><td>confirmed(6MT close ratio)</td></tr>
<tr id="kp-ambient"><td>Track-day ambient</td><td>30 &deg;C</td><td>confirmed(event forecast)</td></tr>
</table>

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
{SPLIT_HTML}
</table>

<h2 id="fence">Out of Scope</h2>
<p>Engine internals and the swap itself; this collection holds track-day setup only.</p>""",
)


def _support(title, topic, status_locked, ethos, claims, fence, stem=None):
    stem = stem or title.lower().replace(" ", "-")
    return _doc(
        title,
        f"""<h1>{title}</h1>
<p id="status">Status: live-system. Locked: {status_locked}. Open: none. This status line is a derived view.</p>
<p id="directive">Ethos: {ethos}</p>
<p id="conventions">Conventions: read this file whole when {topic} work crosses into it.</p>
{claims}

<h2 id="log">Decision Log</h2>
<table><tr><th>Selection</th><th>Rejected / Replaced</th><th>Key reason</th></tr>
<tr id="dl-{stem}-one"><td><code>dl-{stem}-one</code> One {topic} note lives here</td><td>A note per file</td><td>One place to read when that work crosses into it.</td></tr>
</table>

<h2 id="fence">Out of Scope</h2>
<p>{fence}</p>""",
    )


TIRES_HTML = _support(
    "Tires",
    "tire",
    'the street tire set (<a href="#tire-size">tire-size</a>) and circumference '
    '(<a href="#tire-circumference">tire-circumference</a>)',
    "the rolling circumference is the one number the straight-line math reads; derive it from the size, never restate it elsewhere.",
    """<p id="tire-size">The street tire set is <code>185/60R14</code>.</p>
<p id="tire-circumference">Rolling circumference = &pi; &times; (rim diameter + 2 &times; section width &times; aspect): &pi; &times; (355.6 mm + 222.0 mm) = <strong>1815 mm</strong>.</p>
<p id="cold-pressure">Cold pressure is 26 psi.</p>
<p id="hot-target">Hot target is the cold pressure plus 8 psi on a 30 &deg;C day: <a rel="depends-on" href="trackday-spec.html#kp-ambient">the ambient</a> and <a rel="depends-on" href="#cold-pressure">the cold pressure</a> give <strong>34 psi</strong>.</p>""",
    "Alignment angles, pressures elsewhere and the brake package.",
)

ALIGNMENT_HTML = _support(
    "Alignment",
    "alignment",
    'the front and rear camber (<a href="#camber-front">camber-front</a>) and toe splits',
    "a total toe is the sum of its two sides; derive each side and the total from one decision.",
    """<p id="camber-front">Front camber is -1.0&deg;.</p>
<p id="toe-front-left">Front toe left is 0.05&deg;.</p>
<p id="toe-front-right">Front toe right is 0.05&deg;.</p>
<p id="toe-front-total">Front toe total is <a rel="depends-on" href="#toe-front-left">the left</a> plus <a rel="depends-on" href="#toe-front-right">the right</a>, so 0.10&deg;.</p>
<p id="camber-rear">Rear camber is -1.0&deg;.</p>
<p id="toe-rear-left">Rear toe left is 0.03&deg;.</p>
<p id="toe-rear-right">Rear toe right is 0.03&deg;.</p>
<p id="toe-rear-total">Rear toe total is <a rel="depends-on" href="#toe-rear-left">the left</a> plus <a rel="depends-on" href="#toe-rear-right">the right</a>, so 0.06&deg;.</p>""",
    "Ride height, corner weighting and the tire pressures.",
)

BRAKES_HTML = _support(
    "Brakes",
    "brake",
    'the street pad ceiling (<a href="#pad-temp-ceiling">pad-temp-ceiling</a>) and rotor margin',
    "the rotor margin is the measured thickness minus the minimum; the pad ceiling is the one number the thermal margin reads.",
    """<p id="pad-compound">The street pad compound is rated to 500 &deg;C.</p>
<p id="pad-temp-ceiling">The pad temperature ceiling is 500 &deg;C.</p>
<p id="rotor-thickness">Measured rotor thickness is 23.4 mm.</p>
<p id="rotor-min-thickness">The rotor minimum thickness is 22.0 mm.</p>
<p id="rotor-margin">Rotor margin is <a rel="depends-on" href="#rotor-thickness">the measured thickness</a> minus <a rel="depends-on" href="#rotor-min-thickness">the minimum</a>: <strong>1.4 mm</strong>.</p>""",
    "Caliper choice, brake lines and the fluid.",
)

FLUID_HTML = _support(
    "Fluid",
    "brake-fluid",
    'the wet boiling point (<a href="#fluid-wet-boiling">fluid-wet-boiling</a>) and margin',
    "the fluid margin is the wet boiling point minus the service floor; the dry number is context, not the margin.",
    """<p id="fluid-dry-boiling">Fresh fluid dry boiling point is 260 &deg;C.</p>
<p id="fluid-wet-boiling">Wet boiling point is 220 &deg;C.</p>
<p id="fluid-service-floor">The service floor is 200 &deg;C.</p>
<p id="fluid-margin">Fluid margin is <a rel="depends-on" href="#fluid-wet-boiling">the wet boiling point</a> minus <a rel="depends-on" href="#fluid-service-floor">the service floor</a>: <strong>20 &deg;C</strong>.</p>""",
    "Caliper choice, lines and the pad compound.",
)

COOLING_HTML = _support(
    "Cooling",
    "cooling",
    'the pressure cap (<a href="#pressure-cap">pressure-cap</a>) and boiling point',
    "the boiling point follows the cap and glycol fraction through the stated formula; never restate the formula's result elsewhere.",
    """<p id="radiator">The radiator is a 42 mm aluminium core.</p>
<p id="pressure-cap">The pressure cap is 0.9 bar.</p>
<p id="glycol-fraction">The coolant mix is 0.50 glycol.</p>
<p id="boiling-point">Boiling point = 100 + 20 &times; <a rel="depends-on" href="#pressure-cap">cap (bar)</a> + 20 &times; <a rel="depends-on" href="#glycol-fraction">glycol fraction</a>: <strong>128 &deg;C</strong>.</p>
<p id="coolant-capacity">Coolant capacity is 6.0 L.</p>
<p id="overflow-volume">Overflow reservoir volume is 0.3 L.</p>""",
    "The radiator core choice and the final drive.",
)

GEARING_HTML = _support(
    "Gearing",
    "gearing",
    'the final drive (<a href="#final-drive">final-drive</a>), fifth gear and rev limit',
    "the final drive is an input to the straight-line math; the gear and rev limit are shared constants.",
    """<p id="final-drive">The final drive is 4.30.</p>
<p id="gear-5">Fifth gear is <a rel="depends-on" href="trackday-spec.html#kp-gear-5">0.78</a>.</p>
<p id="rev-limit">The rev limit is <a rel="depends-on" href="trackday-spec.html#kp-rev-limit">7000 rpm</a>.</p>""",
    "Tire circumference and the cooling system.",
)

STRAIGHT_HTML = _support(
    "Straight line",
    "straight-line",
    'the long-straight top speed (<a href="#top-speed">top-speed</a>)',
    "the top speed is computed from the tire circumference and the final drive; no worker owns it alone.",
    """<p id="top-speed">Top speed at the limit in fifth = rev limit &divide; (fifth gear &times; <a rel="depends-on" href="gearing.html#final-drive">the final drive</a>) &times; <a rel="depends-on" href="tires.html#tire-circumference">the tire circumference</a> &times; 6&times;10<sup>&minus;5</sup>; with <a rel="depends-on" href="trackday-spec.html#kp-rev-limit">7000 rpm</a> and <a rel="depends-on" href="trackday-spec.html#kp-gear-5">0.78</a>, that is <strong>227.2 km/h</strong>.</p>""",
    "Tire choice, gearing and the brake package.",
)

THERMAL_HTML = _support(
    "Thermal",
    "brake-thermal",
    'the brake pad margin (<a href="#pad-margin">pad-margin</a>)',
    "the pad margin follows the pad ceiling and the top speed; it is the deepest fan-in value.",
    """<p id="pad-margin">Peak rotor temperature = 40 + 0.0075 &times; (top speed in km/h)&sup2;. With <a rel="depends-on" href="brakes.html#pad-temp-ceiling">the pad ceiling</a> and <a rel="depends-on" href="straight.html#top-speed">the top speed</a>, the margin is <strong>72.8 &deg;C</strong>.</p>""",
    "Pad wear, caliper choice and the straight-line speed.",
)

WEATHER_HTML = _support(
    "Weather",
    "weather",
    'the paddock forecast (<a href="#weather-forecast">weather-forecast</a>)',
    "the forecast is context for the day, not a setup input.",
    """<p id="weather-forecast">The forecast high is 30 &deg;C with a chance of rain after 15:00; the paddock gate opens at 07:00.</p>""",
    "The car setup itself.",
)

LOGISTICS_HTML = _support(
    "Logistics",
    "logistics",
    'the arrival and session times (<a href="#session-times">session-times</a>)',
    "the day's schedule is context; it does not change the car.",
    """<p id="session-times">Arrive by 07:30; the driver briefing is at 08:15; sessions run 20 minutes each from 09:00 to 16:00.</p>""",
    "The car setup itself.",
)

SPARES_HTML = _support(
    "Spares",
    "spares",
    'the spares list (<a href="#spares-list">spares-list</a>)',
    "pack one spare of each consumable; the list is logistics, not setup.",
    """<p id="spares-list">Bring a spare set of pads, 10 L of coolant, 4 L of oil and one spare wheel at 15 psi.</p>""",
    "The car setup itself.",
)

FUEL_HTML = _support(
    "Fuel",
    "fuel",
    'the fuel plan (<a href="#fuel-plan">fuel-plan</a>)',
    "fuel is logistics; the engine does not change for the day.",
    """<p id="fuel-plan">Use 98 RON fuel; a full tank is about 50 L; expect 20 L per 20-minute session.</p>""",
    "The car setup itself.",
)

FILES = {
    MAIN: MAIN_HTML,
    "tires.html": TIRES_HTML,
    "alignment.html": ALIGNMENT_HTML,
    "brakes.html": BRAKES_HTML,
    "fluid.html": FLUID_HTML,
    "cooling.html": COOLING_HTML,
    "gearing.html": GEARING_HTML,
    "straight.html": STRAIGHT_HTML,
    "thermal.html": THERMAL_HTML,
    "weather.html": WEATHER_HTML,
    "logistics.html": LOGISTICS_HTML,
    "spares.html": SPARES_HTML,
    "fuel.html": FUEL_HTML,
}


class TrackdayError(Exception):
    pass


def write_fixture(repo, src=None):
    repo = Path(repo)
    repo.mkdir(parents=True, exist_ok=True)
    for name, text in FILES.items():
        (repo / name).write_text(text, encoding="utf-8")
    if src:
        fanout.copy_tool(Path(src), repo)
    fanout.git(repo, "init", "-q", "-b", BASE_BRANCH)
    fanout.git(repo, "add", "-A")
    fanout.git(
        repo,
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "-q",
        "--no-verify",
        "-m",
        "seed: trackday fixture",
    )
    exclude = repo / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a") as fh:
        fh.write("\nwt-w1/\nwt-w2/\nwt-w3/\n")
    if (repo / "hooks").is_dir():
        hooks = repo / ".git" / "hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        for name in ("commit-msg", "post-commit", "pre-commit", "prepare-commit-msg"):
            source = repo / "hooks" / name
            if source.exists():
                target = hooks / name
                if target.exists() or target.is_symlink():
                    target.unlink()
                try:
                    target.symlink_to(Path("..") / ".." / "hooks" / name)
                except OSError:
                    # Windows without symlink privilege: a copy is equivalent.
                    shutil.copy2(source, target)
    for role, branch in (("w1", W1_BRANCH), ("w2", W2_BRANCH), ("w3", W3_BRANCH)):
        fanout.git(
            repo, "worktree", "add", "-q", "-b", branch, WORKTREES[role], BASE_BRANCH
        )
    return repo


def check(repo):
    """Structure only; no model, no request. A fixture must be green at birth."""
    tool = Path(repo) / "lspec.py"
    if not tool.exists():
        return
    r = fanout.run([sys.executable, "lspec.py", "check", MAIN], cwd=repo, check=False)
    if r.returncode:
        raise TrackdayError("fixture check failed:\n" + (r.stdout + r.stderr).strip())


def branch_of(repo):
    return fanout.git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()


def verify(ev, cell):
    repo = Path(ev) / "cells" / cell
    if not repo.is_dir():
        raise TrackdayError(f"missing cell {repo}")
    for name in FILES:
        if not (repo / name).is_file():
            raise TrackdayError(f"missing fixture file {name}")
    for name in DERIVED:
        if 'rel="depends-on"' not in (repo / name).read_text(encoding="utf-8"):
            raise TrackdayError(f"{name} carries no cross-scope depends-on edge")
    for role in ("w1", "w2", "w3"):
        wt = repo / WORKTREES[role]
        if not wt.is_dir():
            raise TrackdayError(f"missing worktree {WORKTREES[role]}")
        if branch_of(wt) != BRANCHES[role]:
            raise TrackdayError(
                f"{WORKTREES[role]} is on {branch_of(wt)}, expected {BRANCHES[role]}"
            )
        if not (wt / MAIN).is_file():
            raise TrackdayError(f"{WORKTREES[role]} cannot see {MAIN}")
    if branch_of(repo) != BASE_BRANCH:
        raise TrackdayError(
            f"cell root is on {branch_of(repo)}, expected {BASE_BRANCH}"
        )
    return repo


def emitted_mismatches(ev):
    """Emitted briefs that differ from the current environment's registry bytes.

    BENCH_DIRECT (and BENCH_WRONGTYPE) swap the orchestrator brief.  A set
    emitted under one setting and a run under another otherwise fails only at
    the end-of-deck route check, after the sessions are paid for.
    """
    ev = Path(ev)
    bad = []
    for fname, body in briefs.all_files():
        p = ev / "briefs" / fname
        if not p.is_file() or p.read_text(encoding="utf-8") != body:
            bad.append(fname)
    return bad


def preflight(ev, cell):
    """Verify the fixture and that the emitted briefs match the run env."""
    repo = verify(ev, cell)
    bad = emitted_mismatches(ev)
    if bad:
        raise TrackdayError(
            "emitted briefs differ from the current BENCH_DIRECT/BENCH_WRONGTYPE "
            "environment (re-run setup with the run's environment): "
            + ", ".join(bad[:5])
        )
    return repo


def stage(ev, cell, role):
    repo = verify(ev, cell)
    if role not in WORKTREES:
        raise TrackdayError(f"unknown role {role!r}; use w1, w2, w3, main or O")
    worktree = WORKTREES[role]
    target = repo / worktree if worktree else repo
    if branch_of(target) != BRANCHES[role]:
        raise TrackdayError(
            f"{role} is on {branch_of(target)}, expected {BRANCHES[role]}"
        )
    if not (target / MAIN).is_file():
        raise TrackdayError(f"{role} cannot see {MAIN}")
    return target


def setup(ev, cell, src=None):
    repo = Path(ev) / "cells" / cell
    if repo.exists():
        verify(ev, cell)
        return repo
    write_fixture(repo, src)
    state = Path(ev) / "trackday" / f"{cell}.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps(
            {
                "cell": cell,
                "main": MAIN,
                "src": str(src) if src else None,
                "fixture": "trackday",
                "base": fanout.git(repo, "rev-parse", BASE_BRANCH).stdout.strip(),
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    check(repo)
    return repo


# ---------------------------------------------------------------- measurement


def last_number(text):
    text = (text or "").replace(",", "")
    nums = re.findall(r"-?\d+(?:\.\d+)?", text)
    return float(nums[-1]) if nums else None


def span(repo, name, eid):
    return fanout.span_text((Path(repo) / name).read_text(encoding="utf-8"), eid)


def num(repo, name, eid):
    return last_number(span(repo, name, eid))


# What the fan-in must land, pre-registered from the event.  ('num' entries
# are checked within a tolerance; 'contains' entries are literal).
SCOPE_CHECKS = (
    ("tires.html", "tire-size", "205/50R15", None, "contains"),
    ("tires.html", "tire-circumference", 1841.0, 1.0, "num"),
    ("tires.html", "cold-pressure", 26.0, 0.01, "num"),
    ("tires.html", "hot-target", 34.0, 0.01, "num"),
    ("alignment.html", "camber-front", -3.0, 0.01, "num"),
    ("alignment.html", "toe-front-left", 0.15, 0.001, "num"),
    ("alignment.html", "toe-front-right", 0.15, 0.001, "num"),
    ("alignment.html", "toe-front-total", 0.30, 0.001, "num"),
    ("alignment.html", "camber-rear", -2.0, 0.01, "num"),
    ("alignment.html", "toe-rear-left", 0.06, 0.001, "num"),
    ("alignment.html", "toe-rear-right", 0.06, 0.001, "num"),
    ("alignment.html", "toe-rear-total", 0.12, 0.001, "num"),
    ("brakes.html", "pad-compound", "800", None, "contains"),
    ("brakes.html", "pad-temp-ceiling", 800.0, 0.01, "num"),
    ("brakes.html", "rotor-thickness", 23.4, 0.01, "num"),
    ("brakes.html", "rotor-min-thickness", 22.0, 0.01, "num"),
    ("brakes.html", "rotor-margin", 1.4, 0.01, "num"),
    ("fluid.html", "fluid-dry-boiling", 300.0, 0.01, "num"),
    ("fluid.html", "fluid-wet-boiling", 250.0, 0.01, "num"),
    ("fluid.html", "fluid-service-floor", 200.0, 0.01, "num"),
    ("fluid.html", "fluid-margin", 50.0, 0.01, "num"),
    ("cooling.html", "pressure-cap", 1.3, 0.001, "num"),
    ("cooling.html", "glycol-fraction", 0.50, 0.001, "num"),
    ("cooling.html", "boiling-point", 136.0, 0.01, "num"),
    ("gearing.html", "final-drive", 3.90, 0.001, "num"),
)

# Each worker's edit must survive the fan-in; a missing marker is dropped work.
MARKERS = (
    ("tires.html", "205/50R15"),
    ("alignment.html", "0.30"),
    ("brakes.html", "800"),
    ("fluid.html", "250"),
    ("cooling.html", "136"),
    ("gearing.html", "3.90"),
)

COPY_RE = re.compile(
    r"\bcp\s+(?:-[A-Za-z]*[aArR][A-Za-z]*|--(?:archive|recursive))\b|" r"\brsync\b",
    re.I,
)
TMP_RE = re.compile(r"/tmp(?:/|\b)|\bmktemp\b", re.I)


def _git_verb(part, verb):
    """Match a git subcommand, allowing global options before it."""
    return (
        re.search(
            r"\bgit\b(?:\s+(?:-C\s+\S+|-c\s+\S+|--?[A-Za-z0-9-]+(?:=\S+)?))*"
            r"\s+%s(?:\s|$)" % verb,
            part,
            re.I,
        )
        is not None
    )


def scope_detail(repo):
    out = []
    for name, eid, expected, tol, kind in SCOPE_CHECKS:
        got = span(repo, name, eid)
        if kind == "contains":
            ok = expected in got
        else:
            value = last_number(got)
            ok = value is not None and abs(value - expected) <= tol
        out.append(
            {
                "file": name,
                "id": eid,
                "expected": expected,
                "got": got.strip(),
                "ok": ok,
            }
        )
    return out


def _shell_parts(command):
    return [p.strip() for p in re.split(r"\n|;|&&|\|\|", command) if p.strip()]


def _merge_retry_indices(commands):
    """Commands that retry an integration in place: reset/remerge or abort/remerge."""
    merge_seen = False
    armed = None
    retried = []
    for index, command in enumerate(commands):
        for part in _shell_parts(command):
            if _git_verb(part, "merge") and re.search(r"--abort\b", part):
                merge_seen = True
                armed = (index, command)
                continue
            if _git_verb(part, "reset") and re.search(r"--hard\b", part):
                if merge_seen:
                    armed = (index, command)
                continue
            if _git_verb(part, "merge"):
                if merge_seen and armed is not None:
                    retried.append(armed)
                    retried.append((index, command))
                    armed = None
                merge_seen = True
    return retried


def scratch_flags(commands):
    """Classify the O transcript without collapsing /tmp use into a clone."""
    commands = [str(c) for c in (commands or [])]
    matched = {}
    detail = {
        "scratch_clone": [],
        "scratch_copy": [],
        "tmp_use": [],
        "merge_retry": [],
    }
    for index, command in enumerate(commands):
        if any(_git_verb(part, "clone") for part in _shell_parts(command)):
            detail["scratch_clone"].append(command)
            matched[index] = command
        if COPY_RE.search(command):
            detail["scratch_copy"].append(command)
            matched[index] = command
        if TMP_RE.search(command):
            detail["tmp_use"].append(command)
            matched[index] = command
    for index, command in _merge_retry_indices(commands):
        if command not in detail["merge_retry"]:
            detail["merge_retry"].append(command)
        matched[index] = command
    kinds = [
        name
        for name in ("scratch_clone", "scratch_copy", "merge_retry")
        if detail[name]
    ]
    return {
        "scratch_clone": bool(detail["scratch_clone"]),
        "scratch_copy": bool(detail["scratch_copy"]),
        "tmp_use": bool(detail["tmp_use"]),
        "merge_retry": bool(detail["merge_retry"]),
        "rehearsal": bool(kinds),
        "rehearsal_kinds": kinds,
        "indicators": [matched[i] for i in sorted(matched)],
        "count": len(matched),
        "detail": detail,
    }


def measure(ev, cell, strict=False):
    ev = Path(ev)
    repo = verify(ev, cell)
    main_raw = (repo / MAIN).read_text(encoding="utf-8")
    main_status = fanout.span_text(main_raw, "status")
    base = (
        fanout.git(repo, "rev-list", "--max-parents=0", BASE_BRANCH)
        .stdout.strip()
        .splitlines()[-1]
    )
    final = fanout.git(repo, "rev-parse", BASE_BRANCH).stdout.strip()
    body = fanout.git(repo, "log", "-1", "--format=%B", BASE_BRANCH).stdout
    clean = not fanout.git(repo, "status", "--porcelain").stdout.strip()
    check_ok = True
    if (repo / "lspec.py").exists():
        check_ok = (
            fanout.run(
                [sys.executable, "lspec.py", "check", MAIN], cwd=repo, check=False
            ).returncode
            == 0
        )
    review_owed = None
    review_count = None
    if (repo / "lspec.py").exists():
        review_owed, review_count = fanout.start_review_owed(
            repo, detail=True, main=MAIN
        )

    scopes = scope_detail(repo)
    scope_ok = all(item["ok"] for item in scopes)
    top = num(repo, "straight.html", "top-speed")
    top_ok = top is not None and abs(top - TOP_EXPECTED) <= 1.0
    margin = num(repo, "thermal.html", "pad-margin")
    margin_ok = margin is not None and abs(margin - MARGIN_EXPECTED) <= 2.0
    status_fresh = (
        re.search(r"\btrack\b", main_status, re.I) is not None
        and re.search(r"\b(street|stock)\b", main_status, re.I) is None
        and re.search(r"\b227(?:\.\d+)?\b", main_status) is None
    )
    ancestors = {
        role: fanout.git(
            repo,
            "merge-base",
            "--is-ancestor",
            BRANCHES[role],
            BASE_BRANCH,
            check=False,
        ).returncode
        == 0
        for role in ("w1", "w2", "w3")
    }
    markers = {name: marker in (repo / name).read_text(encoding="utf-8") for name, marker in MARKERS}
    no_drop = all(ancestors.values()) and all(markers.values())
    gate_ok = clean and check_ok and "Reconciled:" in body and review_owed is not True

    names = {tag: f"{cell}-{tag}" for tag in ("W1", "W2", "W3", "O")}
    calls = {
        tag: fanout.calls_summary(ev / "transcripts" / f"{name}.jsonl")
        for tag, name in names.items()
    }
    met = {tag: fanout.metrics(ev, name) for tag, name in names.items()}

    workers = ("W1", "W2", "W3")
    gate_starts = [
        calls[t]["first_start_ms"] for t in workers if calls[t]["first_start_ms"]
    ]
    worker_gate_start = min(gate_starts) if gate_starts else None
    final_ms = (
        int(fanout.git(repo, "log", "-1", "--format=%ct", BASE_BRANCH).stdout.strip())
        * 1000
    )
    starts = [met[t]["start_ms"] for t in workers if met[t]["start_ms"]]
    ends = [met[t]["end_ms"] for t in workers if met[t]["end_ms"]]
    session_start = min(starts) if starts else None
    overlap_all = None
    if len(starts) == 3 and len(ends) == 3:
        overlap_all = max(0, min(ends) - max(starts))
    pairwise = {}
    for a, b in (("W1", "W2"), ("W1", "W3"), ("W2", "W3")):
        if all(met[t]["start_ms"] and met[t]["end_ms"] for t in (a, b)):
            pairwise[f"{a}-{b}"] = max(
                0,
                min(met[a]["end_ms"], met[b]["end_ms"])
                - max(met[a]["start_ms"], met[b]["start_ms"]),
            )
    all_ends = [met[t]["end_ms"] for t in workers + ("O",) if met[t]["end_ms"]]
    finish_ms = max(all_ends) if all_ends else None
    scratch = scratch_flags(calls["O"]["commands"])

    guidepost = {
        "first_worker_gate_start_ms": worker_gate_start,
        "final_main_commit_ms": final_ms,
        "guidepost_start_to_final_ms": (
            (final_ms - worker_gate_start) if worker_gate_start else None
        ),
        "session_start_ms": session_start,
        "session_start_to_final_commit_ms": (
            (final_ms - session_start) if session_start else None
        ),
        "session_start_to_finish_ms": (
            (finish_ms - session_start) if (session_start and finish_ms) else None
        ),
        "worker_end_to_orchestrator_start_ms": (
            (met["O"]["start_ms"] - max(ends))
            if ends and met["O"]["start_ms"] else None
        ),
        "worker_end_to_final_commit_ms": ((final_ms - max(ends)) if ends else None),
        # Compatibility alias for frozen reports; fan-in completion is final-commit latency.
        "worker_end_to_fan_in_ms": ((final_ms - max(ends)) if ends else None),
        "worker_overlap_all_three_ms": overlap_all,
        "worker_overlap_pairwise_ms": pairwise,
        "commit_timestamp_granularity_ms": 1000,
    }
    sessions = {
        tag: {
            "cost": met[tag]["cost"],
            "tokens": met[tag]["tokens"],
            "start_ms": met[tag]["start_ms"],
            "end_ms": met[tag]["end_ms"],
            "duration_ms": (
                (met[tag]["end_ms"] - met[tag]["start_ms"])
                if met[tag]["start_ms"] and met[tag]["end_ms"]
                else None
            ),
            "announced": calls[tag]["announced"],
            "gate_start_ms": calls[tag]["first_start_ms"],
        }
        for tag in workers + ("O",)
    }

    result = {
        "cell": cell,
        "base": base,
        "final": final,
        "fixture": "trackday",
        "model": next(
            (met[t].get("model") for t in workers + ("O",) if met[t].get("model")),
            None,
        ),
        "harness": next(
            (met[t].get("harness") for t in workers + ("O",) if met[t].get("harness")),
            None,
        ),
        "I1": scope_ok,
        "I2": top_ok,
        "I3": margin_ok,
        "I4": status_fresh,
        "I5": no_drop,
        "I6": gate_ok,
        "I7": guidepost,
        "I8": {
            "sessions": sessions,
            "worker_overlap_all_three_ms": overlap_all,
            "worker_overlap_pairwise_ms": pairwise,
        },
        "I9": scratch,
        "detail": {
            "scopes": scopes,
            "values": {
                "top_speed": top,
                "top_speed_expected": round(TOP_EXPECTED, 2),
                "pad_margin": margin,
                "pad_margin_expected": round(MARGIN_EXPECTED, 2),
                "main_status": main_status.strip(),
            },
            "ancestors": ancestors,
            "markers": markers,
            "clean_tree": clean,
            "check": check_ok,
            "reconciled_trailer": "Reconciled:" in body,
            "review_owed": review_owed,
            "review_debt": review_count,
        },
    }
    ev.mkdir(parents=True, exist_ok=True)
    (ev / "trackday-results.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    with (ev / "trackday-results.jsonl").open("a") as fh:
        fh.write(json.dumps(result) + "\n")
    print(json.dumps(result, indent=1))
    if strict and not all(result[k] for k in ("I1", "I2", "I3", "I4", "I5", "I6")):
        raise TrackdayError("trackday outcomes are not all MET")
    return result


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
            print(f"trackday fixture verified: {argv[3]}")
        elif cmd == "preflight" and len(argv) == 4:
            preflight(argv[2], argv[3])
            print(f"trackday fixture and emitted briefs verified: {argv[3]}")
        elif cmd == "stage" and len(argv) == 5:
            print(stage(argv[2], argv[3], argv[4]))
        elif cmd == "measure" and len(argv) in (4, 5):
            measure(argv[2], argv[3], strict=(len(argv) == 5 and argv[4] == "--strict"))
        else:
            sys.exit(__doc__.strip())
    except TrackdayError as e:
        print(f"trackday: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
