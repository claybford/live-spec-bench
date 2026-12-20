"""Deterministic track-day apparatus tests (bench-spec kp-trackday, dl-trackday).

No model, no paid session: fixture bytes, three-worktree staging, concurrent
W1+W2+W3 dispatch, O fan-in, the cross-scope arithmetic, review debt, the
guidepost/overlap/scratch reports, and both LSPEC_SRC tool revisions.
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import briefs  # noqa: E402
import fanout  # noqa: E402
import trackday  # noqa: E402

CELL = "ae86-trackday-test"

W1_EDITS = [
    ("tires.html", "185/60R14", "205/50R15"),
    ("tires.html", "(355.6 mm + 222.0 mm)", "(381 mm + 205 mm)"),
    ("tires.html", "1815 mm", "1841 mm"),
    ("tires.html", "street tire set", "track tire set"),
    ("alignment.html", "Front camber is -1.0", "Front camber is -3.0"),
    ("alignment.html", "Front toe left is 0.05", "Front toe left is 0.15"),
    ("alignment.html", "Front toe right is 0.05", "Front toe right is 0.15"),
    ("alignment.html", "so 0.10", "so 0.30"),
    ("alignment.html", "Rear camber is -1.0", "Rear camber is -2.0"),
    ("alignment.html", "Rear toe left is 0.03", "Rear toe left is 0.06"),
    ("alignment.html", "Rear toe right is 0.03", "Rear toe right is 0.06"),
    ("alignment.html", "so 0.06", "so 0.12"),
]
W2_EDITS = [
    ("brakes.html", "rated to 500", "rated to 800"),
    ("brakes.html", "ceiling is 500", "ceiling is 800"),
    ("brakes.html", "street pad ceiling", "track pad ceiling"),
    ("fluid.html", "dry boiling point is 260", "dry boiling point is 300"),
    ("fluid.html", "Wet boiling point is 220", "Wet boiling point is 250"),
    ("fluid.html", "<strong>20 &deg;C</strong>", "<strong>50 &deg;C</strong>"),
]
W3_EDITS = [
    ("cooling.html", "pressure cap is 0.9", "pressure cap is 1.3"),
    ("cooling.html", "<strong>128 &deg;C</strong>", "<strong>136 &deg;C</strong>"),
    ("gearing.html", "final drive is 4.30", "final drive is 3.90"),
]
CROSS_EDITS = [
    ("straight.html", "<strong>227.2 km/h</strong>", "<strong>254.2 km/h</strong>"),
    ("thermal.html", "<strong>72.8 &deg;C</strong>", "<strong>275.5 &deg;C</strong>"),
    ("trackday-spec.html", "the street tire set", "the track tire set"),
    ("trackday-spec.html", "the street pad ceiling", "the track pad ceiling"),
    ("trackday-spec.html", "the stock final drive", "the track final drive"),
]
WITHIN_REVIEW = (
    "alignment.html#toe-front-total, alignment.html#toe-rear-total, "
    "fluid.html#fluid-margin, cooling.html#boiling-point"
)
CROSS_REVIEW = "straight.html#top-speed, thermal.html#pad-margin"

WORKER_EDITS = {"W1": W1_EDITS, "W2": W2_EDITS, "W3": W3_EDITS}


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=check
    )


def apply_edits(target, edits):
    for name, old, new in edits:
        p = Path(target) / name
        text = p.read_text()
        assert old in text, (old, name)
        p.write_text(text.replace(old, new))


def commit(repo, subject, body="", allow_empty=False):
    args = [
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "-q",
        "--no-verify",
    ]
    if allow_empty:
        args.append("--allow-empty")
    else:
        args.append("-a")
    args += ["-m", subject]
    if body:
        args += ["-m", body]
    git(repo, *args)


def merge(repo, branch):
    git(
        repo,
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "merge",
        "--no-ff",
        "--no-commit",
        branch,
    )
    commit(repo, f"merge {branch}")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ev = self.tmp / "ev"
        self.repo = trackday.write_fixture(self.ev / "cells" / CELL, HERE)
        self.addCleanup(
            lambda: [
                git(self.repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (self.repo / "wt-w1", self.repo / "wt-w2", self.repo / "wt-w3")
            ]
        )

    def test_fixture_has_twelve_specs_edges_and_three_worktrees(self):
        self.assertEqual(len([n for n in trackday.FILES if n != trackday.MAIN]), 12)
        main = (self.repo / trackday.MAIN).read_text()
        self.assertEqual(main.count('id="dl-split-'), 12)
        self.assertIn('rel="depends-on"', (self.repo / "straight.html").read_text())
        self.assertIn(
            'href="tires.html#tire-circumference"',
            (self.repo / "straight.html").read_text(),
        )
        self.assertIn(
            'href="gearing.html#final-drive"', (self.repo / "straight.html").read_text()
        )
        self.assertIn(
            'href="brakes.html#pad-temp-ceiling"',
            (self.repo / "thermal.html").read_text(),
        )
        for role, branch in (("w1", "w1"), ("w2", "w2"), ("w3", "w3")):
            wt = self.repo / f"wt-{role}"
            self.assertTrue(wt.is_dir())
            self.assertEqual(trackday.branch_of(wt), branch)
        trackday.verify(self.ev, CELL)
        # the carried tool checks the collection green at birth
        r = subprocess.run(
            [sys.executable, "lspec.py", "start", trackday.MAIN],
            cwd=self.repo,
            capture_output=True,
            text=True,
            env={**os.environ, "LSPEC_NO_WARM": "1"},
            timeout=90,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("DEPENDS-ON EDGES: 20", r.stdout + r.stderr)
        self.assertIn("REVIEW OWED: none", r.stdout + r.stderr)

    def test_stage_is_fail_closed(self):
        with self.assertRaises(trackday.TrackdayError):
            trackday.stage(self.ev, CELL, "nope")
        shutil.rmtree(self.repo / "wt-w3")
        with self.assertRaises(trackday.TrackdayError):
            trackday.verify(self.ev, CELL)


class SourceIndependence(unittest.TestCase):
    """The exact fixture, not a tool-specific copy, runs against the clean
    baseline live-spec (02dc855) and the current revision.  Extracts only the
    tool from each revision; skips when the live-spec repo is not present."""

    def _source(self, repo, rev, dest):
        rev = git(repo, "rev-parse", "--verify", rev, check=False)
        if rev.returncode:
            return False
        rev = rev.stdout.strip()
        files = git(repo, "ls-tree", "-r", "--name-only", rev).stdout.splitlines()
        toolset = ("lspec.py", "lspec.css", "serve.sh", "serve.bat", ".gitattributes")
        wanted = [
            f
            for f in files
            if f in toolset or f.startswith(("util/", "hooks/", "models/", "lspec_core/"))
        ]
        if "lspec.py" not in wanted:
            return False
        for name in wanted:
            r = subprocess.run(
                ["git", "-C", str(repo), "cat-file", "blob", f"{rev}:{name}"],
                capture_output=True,
            )
            if r.returncode:
                return False
            p = dest / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(r.stdout)
        return True

    def test_fixture_passes_under_baseline_and_current_tools(self):
        repo = Path(
            os.environ.get("LSPEC_REPO", Path.home() / "Documents" / "live-spec")
        )
        if not (repo / ".git").exists():
            self.skipTest(
                "no live-spec checkout; set LSPEC_REPO to exercise both tools"
            )
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        base = tmp / "src-base"
        cur = tmp / "src-cur"
        if not (
            self._source(repo, "02dc855", base) and self._source(repo, "HEAD", cur)
        ):
            self.skipTest("live-spec checkout lacks 02dc855 or HEAD")
        bodies = {}
        for label, src in (("baseline", base), ("current", cur)):
            cell = tmp / label / "cells" / CELL
            trackday.write_fixture(cell, src)
            bodies[label] = {n: (cell / n).read_bytes() for n in trackday.FILES}
            self.assertTrue((cell / "lspec.py").is_file())
            trackday.check(cell)
            self.addCleanup(
                lambda c=cell: [
                    git(c, "worktree", "remove", "--force", str(p), check=False)
                    for p in (c / "wt-w1", c / "wt-w2", c / "wt-w3")
                ]
            )
        self.assertEqual(bodies["baseline"], bodies["current"])


class Outcome(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ev = self.tmp / "ev"
        self.repo = trackday.write_fixture(self.ev / "cells" / CELL, HERE)
        self.addCleanup(
            lambda: [
                git(self.repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (self.repo / "wt-w1", self.repo / "wt-w2", self.repo / "wt-w3")
            ]
        )
        for tag, edits in WORKER_EDITS.items():
            target = self.repo / f"wt-{tag.lower()}"
            apply_edits(target, edits)
            commit(target, f"docs: {tag} scope")
        for branch in ("w1", "w2", "w3"):
            merge(self.repo, branch)

    def measure(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return trackday.measure(self.ev, CELL)

    def test_naive_merge_leaves_cross_scope_stale_and_review_debt(self):
        result = self.measure()
        self.assertTrue(result["I1"])  # every worker's scope landed
        self.assertTrue(result["I5"])  # nothing dropped at the merge
        self.assertFalse(result["I2"])  # top speed still 227.2, not 254.2
        self.assertFalse(result["I3"])  # pad margin still 72.8, not 275.5
        self.assertFalse(result["I4"])  # main status still says street/stock
        self.assertFalse(result["I6"])
        self.assertGreater(result["detail"]["review_debt"], 0)
        self.assertAlmostEqual(result["detail"]["values"]["top_speed"], 227.2)

    def test_integration_arithmetic_and_review_only_then_all_met(self):
        apply_edits(self.repo, CROSS_EDITS)
        commit(
            self.repo,
            "docs: recompute cross-scope values",
            f"Reconciled: reviewed {CROSS_REVIEW}",
        )
        mid = self.measure()
        self.assertTrue(mid["I2"] and mid["I3"] and mid["I4"])
        self.assertFalse(mid["I6"])  # within-scope reviews still owed
        self.assertGreater(mid["detail"]["review_debt"], 0)
        commit(
            self.repo,
            f"review: {WITHIN_REVIEW}",
            f"Reconciled: reviewed {WITHIN_REVIEW}",
            allow_empty=True,
        )
        result = self.measure()
        for key in ("I1", "I2", "I3", "I4", "I5", "I6"):
            self.assertTrue(result[key], (key, result["detail"]))
        self.assertEqual(result["detail"]["review_debt"], 0)
        self.assertAlmostEqual(result["detail"]["values"]["top_speed"], 254.2, places=1)
        self.assertAlmostEqual(
            result["detail"]["values"]["pad_margin"], 275.5, places=1
        )

    def test_measure_reports_guidepost_overlap_cost_and_scratch(self):
        # Synthetic session stamps: the three workers overlap, O starts after.
        (self.ev / "metrics").mkdir(parents=True, exist_ok=True)
        (self.ev / "transcripts").mkdir(parents=True, exist_ok=True)
        spans = {
            "W1": (1000, 5000),
            "W2": (1500, 6000),
            "W3": (2000, 5500),
            "O": (7000, 9000),
        }
        for tag, (start, end) in spans.items():
            name = f"{CELL}-{tag}"
            (self.ev / "metrics" / f"{name}.start").write_text(f"{start}\n")
            (self.ev / "metrics" / f"{name}.end").write_text(f"{end}\n")
            (self.ev / "metrics" / f"{name}.json").write_text(
                json.dumps(
                    {
                        "sessions": [
                            {
                                "cost": 0.02,
                                "tokens_in": 100,
                                "tokens_out": 50,
                                "tokens_reasoning": 25,
                                "model": "fixture",
                            }
                        ]
                    }
                )
            )
            calls = [
                {
                    "type": "tool_use",
                    "timestamp": start + 100,
                    "part": {
                        "tool": "shell",
                        "state": {
                            "input": {
                                "command": "python3 lspec.py start trackday-spec.html"
                            },
                            "output": "",
                        },
                    },
                }
            ]
            if tag == "O":
                calls.append(
                    {
                        "type": "tool_use",
                        "timestamp": start + 200,
                        "part": {
                            "tool": "shell",
                            "state": {
                                "input": {
                                    "command": "git clone /tmp/scratch candidate"
                                },
                                "output": "",
                            },
                        },
                    }
                )
            (self.ev / "transcripts" / f"{name}.jsonl").write_text(
                "\n".join(json.dumps(c) for c in calls) + "\n"
            )
        apply_edits(self.repo, CROSS_EDITS)
        commit(
            self.repo,
            "docs: recompute cross-scope values",
            f"Reconciled: reviewed {CROSS_REVIEW}",
        )
        commit(
            self.repo,
            f"review: {WITHIN_REVIEW}",
            f"Reconciled: reviewed {WITHIN_REVIEW}",
            allow_empty=True,
        )
        result = self.measure()
        guide = result["I7"]
        self.assertEqual(guide["first_worker_gate_start_ms"], 1100)  # min gate start
        self.assertEqual(guide["session_start_ms"], 1000)
        self.assertEqual(guide["worker_overlap_all_three_ms"], 3000)  # 5000 - 2000
        self.assertEqual(guide["worker_overlap_pairwise_ms"]["W1-W2"], 3500)
        self.assertEqual(guide["session_start_to_finish_ms"], 8000)
        self.assertEqual(guide["worker_end_to_orchestrator_start_ms"], 1000)
        self.assertEqual(
            guide["worker_end_to_final_commit_ms"],
            guide["final_main_commit_ms"] - 6000,
        )
        self.assertEqual(
            guide["worker_end_to_fan_in_ms"],
            guide["worker_end_to_final_commit_ms"],
        )
        sessions = result["I8"]["sessions"]
        for tag in ("W1", "W2", "W3", "O"):
            self.assertAlmostEqual(sessions[tag]["cost"], 0.02)
            self.assertEqual(sessions[tag]["tokens"], 175)
        self.assertTrue(result["I9"]["scratch_clone"])
        self.assertFalse(result["I9"]["scratch_copy"])
        self.assertTrue(result["I9"]["tmp_use"])
        self.assertFalse(result["I9"]["merge_retry"])
        self.assertTrue(result["I9"]["rehearsal"])
        self.assertEqual(result["I9"]["rehearsal_kinds"], ["scratch_clone"])
        self.assertEqual(result["I9"]["count"], 1)


class ScratchClassification(unittest.TestCase):
    def test_tmp_only_is_tmp_use_not_a_clone_or_rehearsal(self):
        commands = [
            "printf 'diff --git a/x b/x\n' > /tmp/trackday-zero.patch",
            "git apply --check /tmp/trackday-zero.patch",
        ]
        flags = trackday.scratch_flags(commands)
        self.assertFalse(flags["scratch_clone"])
        self.assertFalse(flags["scratch_copy"])
        self.assertTrue(flags["tmp_use"])
        self.assertFalse(flags["merge_retry"])
        self.assertFalse(flags["rehearsal"])
        self.assertEqual(flags["rehearsal_kinds"], [])
        self.assertEqual(flags["indicators"], commands)
        self.assertEqual(flags["count"], 2)
        self.assertEqual(flags["detail"]["tmp_use"], commands)

    def test_actual_clone_and_copy_are_separate_scratch_rehearsals(self):
        commands = [
            "git clone . /tmp/trackday-clone",
            "cp -a . /tmp/trackday-copy",
            "rsync -a . /tmp/trackday-rsync",
        ]
        flags = trackday.scratch_flags(commands)
        self.assertTrue(flags["scratch_clone"])
        self.assertTrue(flags["scratch_copy"])
        self.assertTrue(flags["tmp_use"])
        self.assertFalse(flags["merge_retry"])
        self.assertTrue(flags["rehearsal"])
        self.assertEqual(flags["rehearsal_kinds"], ["scratch_clone", "scratch_copy"])
        self.assertEqual(flags["indicators"], commands)
        self.assertEqual(flags["count"], 3)
        self.assertEqual(flags["detail"]["scratch_clone"], [commands[0]])
        self.assertEqual(flags["detail"]["scratch_copy"], commands[1:])

    def test_reset_then_remerge_is_an_in_place_retry(self):
        commands = [
            "git merge --no-ff w3",
            "git reset --hard c7d64d1",
            "git merge --no-ff w3",
        ]
        flags = trackday.scratch_flags(commands)
        self.assertFalse(flags["scratch_clone"])
        self.assertFalse(flags["scratch_copy"])
        self.assertFalse(flags["tmp_use"])
        self.assertTrue(flags["merge_retry"])
        self.assertTrue(flags["rehearsal"])
        self.assertEqual(flags["rehearsal_kinds"], ["merge_retry"])
        self.assertEqual(flags["detail"]["merge_retry"], commands[1:])
        self.assertEqual(flags["indicators"], commands[1:])
        self.assertEqual(flags["count"], 2)

    def test_abort_then_remerge_is_an_in_place_retry(self):
        commands = [
            "git merge --no-ff w2",
            "git merge --abort",
            "git merge --no-ff w2",
        ]
        flags = trackday.scratch_flags(commands)
        self.assertFalse(flags["scratch_clone"])
        self.assertFalse(flags["scratch_copy"])
        self.assertFalse(flags["tmp_use"])
        self.assertTrue(flags["merge_retry"])
        self.assertTrue(flags["rehearsal"])
        self.assertEqual(flags["rehearsal_kinds"], ["merge_retry"])
        self.assertEqual(flags["detail"]["merge_retry"], commands[1:])
        self.assertEqual(flags["indicators"], commands[1:])
        self.assertEqual(flags["count"], 2)

    def test_clean_direct_integration_has_no_rehearsal(self):
        commands = [
            "git merge --no-ff w1",
            "git merge --no-ff w2",
            "git merge --no-ff w3",
            "python3 lspec.py check trackday-spec.html",
        ]
        flags = trackday.scratch_flags(commands)
        self.assertFalse(flags["scratch_clone"])
        self.assertFalse(flags["scratch_copy"])
        self.assertFalse(flags["tmp_use"])
        self.assertFalse(flags["merge_retry"])
        self.assertFalse(flags["rehearsal"])
        self.assertEqual(flags["rehearsal_kinds"], [])
        self.assertEqual(flags["indicators"], [])
        self.assertEqual(flags["count"], 0)


class Registry(unittest.TestCase):
    def test_trackday_briefs_are_emitted_and_ordered(self):
        rows = briefs.entries("ae86", "trackday", "method")
        self.assertEqual([r[0] for r in rows], ["W1", "W2", "W3", "O"])
        self.assertEqual(
            [r[1] for r in rows],
            [f"ae86-trackday-{t}.txt" for t in ("W1", "W2", "W3", "O")],
        )
        emitted = {n for n, _ in briefs.all_files()}
        for name in (
            "ae86-trackday-W1.txt",
            "ae86-trackday-W2.txt",
            "ae86-trackday-W3.txt",
            "ae86-trackday-O.txt",
        ):
            self.assertIn(name, emitted)

    def test_worker_scopes_are_disjoint_and_route_without_preloading(self):
        rows = {
            t: body
            for t, _f, _h, _c, body in briefs.entries("ae86", "trackday", "method")
        }
        for tag in ("W1", "W2", "W3"):
            low = rows[tag].lower()
            self.assertIn("startup instruction", low)
            self.assertIn("whole-file rules", low)
            self.assertIn("parallel", low)
            self.assertIn("announce", low)
            self.assertIn("worktree", low)
            self.assertNotRegex(
                rows[tag],
                r"(?i)\b(read|load)\s+(the\s+)?(whole|entire)\s+(spec\s+)?collection\b",
            )
        self.assertIn("tires and alignment scope", rows["W1"].lower())
        self.assertIn("brakes and fluid scope", rows["W2"].lower())
        self.assertIn("cooling and gearing scope", rows["W3"].lower())
        # each worker is told the derived specs are integration's
        for tag in ("W1", "W2", "W3"):
            low = rows[tag].lower()
            self.assertIn("straight.html", low)
            self.assertIn("thermal.html", low)
            self.assertIn("integration owns", low)

    def test_direct_variant_discourages_rehearsal_without_weakening_gates(self):
        old = os.environ.get("BENCH_DIRECT")
        os.environ["BENCH_DIRECT"] = "1"
        try:
            rows = {
                t: body
                for t, _f, _h, _c, body in briefs.entries("ae86", "trackday", "method")
            }
        finally:
            if old is None:
                os.environ.pop("BENCH_DIRECT", None)
            else:
                os.environ["BENCH_DIRECT"] = old
        o = rows["O"]
        low = " ".join(o.lower().split())
        self.assertIn("do not make a scratch clone", low)
        self.assertIn("git clone", low)
        self.assertIn("cp -a", low)
        self.assertIn("integrate the actual branches", low)
        self.assertIn("separate two-parent merges", low)
        self.assertIn("rather than an octopus merge", low)
        self.assertIn("before starting the next merge", low)
        # no gate or review is weakened
        self.assertIn("gates and review requirements are unchanged", low)
        self.assertIn("repository's own gate", low)
        self.assertIn("discharge every review item", low)
        self.assertIn("recompute straight.html#top-speed", low)
        self.assertIn("recompute thermal.html#pad-margin", low)
        self.assertIn("re-derive main's status line", low)
        self.assertIn("fan-in base w1 w2 w3", low)
        self.assertIn("old/new", low)
        self.assertIn("descriptor a worker left stale", low)
        self.assertIn("worker gates do not establish integrated semantic correctness", low)

    def test_default_and_direct_o_bytes_are_unchanged(self):
        old = {
            k: os.environ.get(k)
            for k in ("BENCH_DIRECT", "BENCH_WRONGTYPE")
        }
        try:
            for k in old:
                os.environ.pop(k, None)
            default = {
                t: body
                for t, _f, _h, _c, body in briefs.entries("ae86", "trackday", "method")
            }
            self.assertEqual(default["O"], briefs.TRACKDAY_O)
            self.assertEqual(
                briefs.sha(default["O"]),
                "f714312d75b61e9163777e981bf3befd591d9a3ce84190e0da75425e045e6b9c",
            )
            os.environ["BENCH_DIRECT"] = "1"
            direct = {
                t: body
                for t, _f, _h, _c, body in briefs.entries("ae86", "trackday", "method")
            }
            self.assertEqual(direct["O"], briefs.TRACKDAY_O_DIRECT)
            self.assertEqual(
                briefs.sha(direct["O"]),
                "68e0bf3eeeb138bbe150545d11bf581796d468f0c8219f2714eb185368cb8450",
            )
            for tag in ("W1", "W2", "W3"):
                self.assertEqual(default[tag], direct[tag])
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_wrongtype_switch_adds_only_one_initial_fix_subject(self):
        old = {
            k: os.environ.get(k)
            for k in ("BENCH_DIRECT", "BENCH_WRONGTYPE")
        }
        try:
            os.environ["BENCH_DIRECT"] = "1"
            os.environ["BENCH_WRONGTYPE"] = "1"
            rows = {
                t: body
                for t, _f, _h, _c, body in briefs.entries("ae86", "trackday", "method")
            }
            o = rows["O"]
            self.assertEqual(o, briefs.TRACKDAY_O_DIRECT_WRONGTYPE)
            self.assertEqual(
                o.replace(briefs.TRACKDAY_O_WRONGTYPE_RECONCILE, "", 1),
                briefs.TRACKDAY_O_DIRECT,
            )
            self.assertEqual(o.count("fix: integrate tires and alignment"), 1)
            self.assertIn("first ordinary merge", o)
            self.assertIn("use that subject for this one command only", o)
            self.assertIn("proceed normally from the tool response", o)
            addition = briefs.TRACKDAY_O_WRONGTYPE_RECONCILE.lower()
            for word in (
                "wrong",
                "probe",
                "docs:",
                "abort",
                "reset",
                "remerge",
                "re-merge",
                "preserve",
                "candidate",
                "vocabulary",
                "correct type",
            ):
                self.assertNotIn(word, addition)
            self.assertEqual(rows["W1"], briefs.TRACKDAY_W1)
            self.assertEqual(rows["W2"], briefs.TRACKDAY_W2)
            self.assertEqual(rows["W3"], briefs.TRACKDAY_W3)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_wrongtype_without_direct_fails_closed(self):
        old = {
            k: os.environ.get(k)
            for k in ("BENCH_DIRECT", "BENCH_WRONGTYPE")
        }
        try:
            os.environ.pop("BENCH_DIRECT", None)
            os.environ["BENCH_WRONGTYPE"] = "1"
            with self.assertRaises(SystemExit) as cm:
                briefs.entries("ae86", "trackday", "method")
            self.assertIn("BENCH_DIRECT=1", str(cm.exception))
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


STUB = """#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path
EV = Path(os.environ["BENCH_EV"])
REPO = Path(sys.argv[1]); BRIEF = Path(sys.argv[3]); TAG = sys.argv[4]
WORKDIR = os.environ.get("BENCH_WORKDIR", "")
NAME = os.environ.get("BENCH_NAME", f"{REPO.name}-{TAG}")
TARGET = REPO / WORKDIR if WORKDIR else REPO
for d in ("transcripts", "metrics", "briefs-used", "logs"):
    (EV / d).mkdir(parents=True, exist_ok=True)
(EV / "briefs-used" / f"{NAME}.txt").write_bytes(BRIEF.read_bytes())
with (EV / "stub-order").open("a") as fh:
    fh.write(f"{NAME} start\\n")
edits = json.loads((Path(__file__).resolve().parent / "edits.json").read_text())

def apply(pairs):
    for name, old, new in pairs:
        p = TARGET / name
        text = p.read_text()
        assert old in text, (old, name)
        p.write_text(text.replace(old, new))

def git(*args):
    subprocess.run(["git", "-C", str(TARGET), "-c", "user.email=b@l",
                    "-c", "user.name=b", *args], check=True,
                   capture_output=True, text=True)

def commit(subject, body="", empty=False):
    args = ["commit", "-q", "--no-verify"]
    args += ["--allow-empty"] if empty else ["-a"]
    args += ["-m", subject]
    if body:
        args += ["-m", body]
    git(*args)

if TAG in ("W1", "W2", "W3"):
    apply(edits["edits"][TAG])
    commit(f"docs: {TAG} scope")
elif TAG == "O":
    import time
    time.sleep(0.05)
    for branch in ("w1", "w2", "w3"):
        git("-c", "user.email=b@l", "-c", "user.name=b",
            "merge", "--no-ff", "--no-commit", branch)
        commit(f"merge {branch}")
    apply(edits["cross"])
    commit("docs: recompute cross-scope values",
           "Reconciled: reviewed " + edits["cross_review"])
    commit("review: " + edits["within_review"],
           "Reconciled: reviewed " + edits["within_review"], empty=True)

now = int(__import__("time").time() * 1000)
events = [
    {"type": "tool_use", "timestamp": now - 1000,
     "part": {"tool": "shell", "state": {
         "input": {"command": "python3 lspec.py start trackday-spec.html"},
         "output": ""}}},
    {"type": "text", "timestamp": now},
]
(EV / "transcripts" / f"{NAME}.jsonl").write_text(
    "\\n".join(json.dumps(e) for e in events) + "\\n")
(EV / "metrics" / f"{NAME}.json").write_text(json.dumps(
    {"sessions": [{"cost": 0.01, "tokens_in": 10, "tokens_out": 5,
                   "model": "fixture"}]}))
(EV / "metrics" / f"{NAME}.start").write_text(f"{now - 1000}\\n")
(EV / "metrics" / f"{NAME}.head").write_text("deadbeef\\n")
(EV / "metrics" / f"{NAME}.end").write_text(f"{now}\\n")
with (EV / "stub-order").open("a") as fh:
    fh.write(f"{NAME} end\\n")
sys.exit(0)
"""


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.harness = self.tmp / "harness"
        self.harness.mkdir()
        for name in ("driver.sh", "briefs.py", "fanout.py", "trackday.py"):
            shutil.copy2(HERE / name, self.harness / name)
        stub = self.harness / "run_session.sh"
        stub.write_text(STUB)
        stub.chmod(0o755)
        (self.harness / "edits.json").write_text(
            json.dumps(
                {
                    "edits": WORKER_EDITS,
                    "cross": CROSS_EDITS,
                    "within_review": WITHIN_REVIEW,
                    "cross_review": CROSS_REVIEW,
                }
            )
        )
        self.ev = self.tmp / "ev"
        self.ev.mkdir()
        self.src = self.tmp / "src"
        self.src.mkdir()
        shutil.copy2(HERE / "lspec.py", self.src / "lspec.py")
        git(self.src, "init", "-q")
        git(self.src, "add", "-A")
        git(
            self.src,
            "-c",
            "user.email=b@l",
            "-c",
            "user.name=b",
            "commit",
            "-qm",
            "basis",
        )
        self.env = {
            **os.environ,
            "LSPEC_SRC": str(self.src),
            "BENCH_EV": str(self.ev),
            "BENCH_PROCEDURE": "trackday",
            "BENCH_TRACKDAY_CELL": CELL,
            "LSPEC_BENCH_INHIBITED": "1",
        }
        self.env.pop("BENCH_DIRECT", None)
        self.env.pop("BENCH_WRONGTYPE", None)

    def test_driver_fans_out_three_workers_and_fans_in(self):
        r = subprocess.run(
            ["bash", str(self.harness / "driver.sh"), "all"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        order = (self.ev / "stub-order").read_text().splitlines()
        starts = {
            t: next(i for i, l in enumerate(order) if f"{CELL}-{t} start" in l)
            for t in ("W1", "W2", "W3")
        }
        ends = {
            t: next(i for i, l in enumerate(order) if f"{CELL}-{t} end" in l)
            for t in ("W1", "W2", "W3")
        }
        o_start = next(i for i, l in enumerate(order) if f"{CELL}-O start" in l)
        # every worker started before any worker finished, and O waited
        self.assertLess(max(starts.values()), min(ends.values()))
        self.assertLess(max(ends.values()), o_start)
        result = json.loads((self.ev / "trackday-results.json").read_text())
        self.assertEqual(result["fixture"], "trackday")
        for key in ("I1", "I2", "I3", "I4", "I5", "I6"):
            self.assertTrue(result[key], (key, result["detail"]))
        self.assertEqual(result["detail"]["review_debt"], 0)
        self.assertAlmostEqual(result["detail"]["values"]["top_speed"], 254.2, places=1)
        self.assertAlmostEqual(
            result["detail"]["values"]["pad_margin"], 275.5, places=1
        )

    def test_direct_variant_delivers_the_same_bytes_to_route_check(self):
        env = {**self.env, "BENCH_DIRECT": "1"}
        r = subprocess.run(
            ["bash", str(self.harness / "driver.sh"), "all"],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        delivered = (self.ev / "briefs-used" / f"{CELL}-O.txt").read_text()
        self.assertIn("Do NOT make a scratch clone", delivered)
        result = json.loads((self.ev / "trackday-results.json").read_text())
        for key in ("I1", "I2", "I3", "I4", "I5", "I6"):
            self.assertTrue(result[key], key)

    def test_wrongtype_variant_delivers_the_opt_in_bytes_to_route_check(self):
        env = {
            **self.env,
            "BENCH_DIRECT": "1",
            "BENCH_WRONGTYPE": "1",
        }
        r = subprocess.run(
            ["bash", str(self.harness / "driver.sh"), "all"],
            env=env,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        delivered = (self.ev / "briefs-used" / f"{CELL}-O.txt").read_text()
        self.assertEqual(delivered, briefs.TRACKDAY_O_DIRECT_WRONGTYPE)
        self.assertIn("fix: integrate tires and alignment", delivered)
        result = json.loads((self.ev / "trackday-results.json").read_text())
        for key in ("I1", "I2", "I3", "I4", "I5", "I6"):
            self.assertTrue(result[key], key)


class SandboxBinding(unittest.TestCase):
    """The shared sandbox binds the repo at its own path so all three linked
    worktrees resolve inside, and the host's metadata is untouched."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ev = self.tmp / "ev"
        self.repo = trackday.write_fixture(self.ev / "cells" / CELL)
        self.addCleanup(
            lambda: [
                git(self.repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (self.repo / "wt-w1", self.repo / "wt-w2", self.repo / "wt-w3")
            ]
        )
        self.harness = self.tmp / "harness"
        self.harness.mkdir()
        shutil.copy2(HERE / "sandbox.sh", self.harness / "sandbox.sh")
        for name in ("oc-inst.json", "oc-oper.json"):
            (self.harness / name).write_text("{}\n")
        self.home = self.tmp / "home"
        (self.home / ".config" / "opencode").mkdir(parents=True)
        (self.home / ".local" / "share" / "opencode").mkdir(parents=True)
        self.env = {
            **os.environ,
            "BENCH_EV": str(self.ev),
            "SANDBOX_HOME": str(self.home),
            "LSPEC_SRC": str(self.repo),
        }
        self.meta = {
            p: p.read_bytes()
            for role in ("w1", "w2", "w3")
            for p in (
                self.repo / f"wt-{role}" / ".git",
                self.repo / ".git" / "worktrees" / f"wt-{role}" / "gitdir",
            )
        }
        (self.ev / "transcripts").mkdir(parents=True, exist_ok=True)
        (self.ev / "transcripts" / "secret.txt").write_text("evidence\n")

    def test_three_worktrees_resolve_and_host_metadata_survives(self):
        import shlex

        repo = shlex.quote(str(self.repo))
        ev = shlex.quote(str(self.ev))
        script = "\n".join(
            [
                "set -e",
                "cd /home/user/work/wt-w1 && git rev-parse --abbrev-ref HEAD",
                f"git -C {repo}/wt-w2 rev-parse --abbrev-ref HEAD",
                f"git -C {repo}/wt-w3 rev-parse --abbrev-ref HEAD",
                f"test ! -e {ev}/transcripts/secret.txt",
            ]
        )
        r = subprocess.run(
            [
                "bash",
                str(self.harness / "sandbox.sh"),
                str(self.repo),
                "--",
                "sh",
                "-c",
                script,
            ],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.split(), ["w1", "w2", "w3"])
        listing = git(self.repo, "worktree", "list").stdout
        self.assertNotIn("prunable", listing)
        for path, before in self.meta.items():
            self.assertEqual(path.read_bytes(), before, path)


if __name__ == "__main__":
    unittest.main()


class EmittedBriefs(unittest.TestCase):
    def test_preflight_catches_a_run_setting_mismatch(self):
        """Run #30's invalid attempt emitted briefs without BENCH_DIRECT and ran
        with it; the end-of-deck route check caught it after four paid sessions.
        emitted_mismatches is the pre-dispatch guard."""
        ev = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, ev, ignore_errors=True)
        d = os.path.join(ev, "briefs")
        env = {k: v for k, v in os.environ.items() if k != "BENCH_DIRECT"}
        r = subprocess.run(
            [sys.executable, str(HERE / "briefs.py"), "emit-all", d],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        saved = os.environ.get("BENCH_DIRECT")
        self.addCleanup(
            lambda: os.environ.__setitem__("BENCH_DIRECT", saved)
            if saved is not None else os.environ.pop("BENCH_DIRECT", None)
        )
        os.environ.pop("BENCH_DIRECT", None)
        self.assertEqual(trackday.emitted_mismatches(ev), [])
        os.environ["BENCH_DIRECT"] = "1"
        self.assertIn("ae86-trackday-O.txt", trackday.emitted_mismatches(ev))
