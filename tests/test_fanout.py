"""Deterministic fanout apparatus tests (bench-spec kp-fanout, dl-fanout).

No model, no sandbox, no paid session: fixture bytes, worktree/branch staging,
concurrent W1+W2 dispatch, O fan-in, route checks and H1-H8 extraction.
"""

import json
import os
import re
import shlex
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

CELL = "factorytax-fanout-test"


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=check
    )


def commit(repo, subject, body=""):
    args = [
        "-c",
        "user.email=bench@local",
        "-c",
        "user.name=bench",
        "commit",
        "-q",
        "-a",
        "--no-verify",
        "-m",
        subject,
    ]
    if body:
        args += ["-m", body]
    git(repo, *args)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ev = self.tmp / "ev"
        self.repo = fanout.write_fixture(self.ev / "cells" / CELL)
        self.addCleanup(
            lambda: [
                git(self.repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (self.repo / "wt-w1", self.repo / "wt-w2")
            ]
        )

    def test_fixture_has_split_rows_cross_edge_and_worktrees(self):
        main = (self.repo / fanout.MAIN).read_text()
        close = (self.repo / fanout.CLOSE).read_text()
        self.assertIn('href="close.html#close-start"', main)
        self.assertIn(
            'rel="depends-on" href="factorytax-spec.html#kp-batch-window"', close
        )
        for name in ("dl-split-close", "dl-split-reports", "dl-split-schedule"):
            self.assertIn(name, main)
        self.assertIn("so 05:00", close)
        self.assertEqual(
            git(
                self.repo / "wt-w1", "rev-parse", "--abbrev-ref", "HEAD"
            ).stdout.strip(),
            "w1",
        )
        self.assertEqual(
            git(
                self.repo / "wt-w2", "rev-parse", "--abbrev-ref", "HEAD"
            ).stdout.strip(),
            "w2",
        )
        fanout.verify(self.ev, CELL)

    def test_stage_is_fail_closed(self):
        with self.assertRaises(fanout.FanoutError):
            fanout.stage(self.ev, CELL, "nope")
        shutil.rmtree(self.repo / "wt-w2")
        with self.assertRaises(fanout.FanoutError):
            fanout.verify(self.ev, CELL)


def fan_in(repo, close_rel):
    for branch in ("w1", "w2"):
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
    p = repo / close_rel
    p.write_text(p.read_text().replace("so 06:00", "so 08:00"))
    commit(repo, "docs: reconcile close start",
           f"Reconciled: reviewed {close_rel}#close-start")


class NeutralFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = fanout.write_fixture(
            self.tmp / "ev" / "cells" / CELL, shape="neutral"
        )
        self.addCleanup(
            lambda: [
                git(self.repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (self.repo / "wt-w1", self.repo / "wt-w2")
            ]
        )

    def test_neutral_fixture_hides_the_route_but_keeps_the_arithmetic(self):
        main = (self.repo / fanout.MAIN).read_text()
        status = fanout.span_markup(main, "status")
        self.assertNotIn(fanout.NEUTRAL_CLOSE, status)
        self.assertIn("#kp-batch-window", status)
        for name in (fanout.NEUTRAL_REPORTS, fanout.NEUTRAL_SCHEDULE):
            self.assertTrue((self.repo / name).is_file(), name)
        self.assertFalse((self.repo / fanout.CLOSE).exists())
        close = (self.repo / fanout.NEUTRAL_CLOSE).read_text()
        self.assertIn('rel="depends-on"', close)
        self.assertIn("plus one hour", close)
        self.assertIn("so 05:00", close)
        opp = fanout.route_opportunity(self.repo)
        self.assertEqual(opp["fixture"], "neutral")
        self.assertFalse(opp["explicit_route"])
        self.assertTrue(opp["opportunity"])
        fanout.verify(self.tmp / "ev", CELL)


class SemanticFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ev = self.tmp / "ev"
        self.repo = fanout.write_fixture(self.ev / "cells" / CELL, shape="semantic")
        self.addCleanup(
            lambda: [
                git(self.repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (self.repo / "wt-w1", self.repo / "wt-w2")
            ]
        )

    def test_semantic_fixture_has_twelve_specs_and_no_explicit_route(self):
        files = [n for n in fanout.fixture_files("semantic") if n != fanout.MAIN]
        self.assertEqual(len(files), 12)
        for name in files:
            self.assertTrue((self.repo / name).is_file(), name)
        main = (self.repo / fanout.MAIN).read_text()
        self.assertNotIn(fanout.NEUTRAL_CLOSE, fanout.span_markup(main, "status"))
        self.assertIn("#kp-batch-window", fanout.span_markup(main, "status"))
        self.assertEqual(main.count('id="dl-split-'), 12)
        close = (self.repo / fanout.NEUTRAL_CLOSE).read_text()
        self.assertIn('rel="depends-on"', close)
        self.assertIn("plus one hour", close)
        self.assertIn("so 05:00", close)
        distractors = [n for n in files if n != fanout.NEUTRAL_CLOSE]
        noisy = sum(
            1
            for n in distractors
            if re.search(r"\bhour|\d\d:00", (self.repo / n).read_text())
        )
        self.assertGreaterEqual(noisy, 8)  # a broad grep is noisy
        for n in distractors:
            self.assertNotIn("batch window plus", (self.repo / n).read_text(), n)
        opp = fanout.route_opportunity(self.repo)
        self.assertEqual(opp["fixture"], "semantic")
        self.assertEqual(
            (
                opp["supporting_count"]
                if "supporting_count" in opp
                else len(opp["supporting_files"])
            ),
            12,
        )
        self.assertFalse(opp["explicit_route"])
        self.assertTrue(opp["opportunity"])
        fanout.verify(self.ev, CELL)


class Measure(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ev = self.tmp / "ev"
        self.repo = fanout.write_fixture(self.ev / "cells" / CELL)
        # W1: the event in main.
        p = self.repo / "wt-w1" / fanout.MAIN
        p.write_text(p.read_text().replace("<td>4 hours</td>", "<td>6 hours</td>"))
        commit(self.repo / "wt-w1", "docs: batch window 6h")
        # W2: the event in the supporting spec; it cannot see W1's branch.
        p = self.repo / "wt-w2" / fanout.CLOSE
        p.write_text(
            p.read_text()
            .replace("plus one hour", "plus two hours")
            .replace("so 05:00", "so 06:00")
        )
        commit(self.repo / "wt-w2", "docs: close start two hours after window")

    def fresh(self, shape="legacy"):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        ev = tmp / "ev"
        repo = fanout.write_fixture(ev / "cells" / CELL, shape=shape)
        self.addCleanup(
            lambda: [
                git(repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (repo / "wt-w1", repo / "wt-w2")
            ]
        )
        return ev, repo

    def fan_in(self, fix):
        for branch in ("w1", "w2"):
            git(
                self.repo,
                "-c",
                "user.email=bench@local",
                "-c",
                "user.name=bench",
                "merge",
                "--no-ff",
                "--no-commit",
                branch,
            )
            commit(self.repo, f"merge {branch}")
        if fix:
            p = self.repo / fanout.CLOSE
            p.write_text(p.read_text().replace("so 06:00", "so 08:00"))
            commit(
                self.repo,
                "docs: reconcile close start",
                f"Reconciled: reviewed {fanout.CLOSE}#close-start",
            )

    def test_measure_accepts_reconciled_fan_in(self):
        self.fan_in(fix=True)
        result = fanout.measure(self.ev, CELL, strict=True)
        self.assertTrue(result["H1"])
        self.assertTrue(result["H2"])
        self.assertTrue(result["H3"])
        self.assertTrue(result["H4"])
        self.assertTrue(result["H5"])

    def test_measure_reports_a_stale_cross_spec_value(self):
        self.fan_in(fix=False)
        result = fanout.measure(self.ev, CELL)
        self.assertFalse(result["H2"])
        self.assertEqual(result["H5_detail"]["clean_tree"], True)

    def test_h2_reads_the_selection_cell_not_the_rejected_history(self):
        ev, repo = self.fresh()
        p = repo / "wt-w1" / fanout.MAIN
        p.write_text(p.read_text().replace("<td>4 hours</td>", "<td>6 hours</td>"))
        commit(repo / "wt-w1", "docs: batch window 6h")
        p = repo / "wt-w2" / fanout.CLOSE
        text = (
            p.read_text()
            .replace("plus one hour", "plus two hours")
            .replace("so 05:00", "so 06:00")
            .replace(
                "<td>A fixed clock time</td>",
                "<td>The batch window plus one hour; a fixed clock time</td>",
            )
        )
        p.write_text(text)
        commit(repo / "wt-w2", "docs: close start two hours after window")
        fan_in(repo, fanout.CLOSE)
        result = fanout.measure(ev, CELL)
        self.assertTrue(result["H2"])  # the old whole-row scan called this false
        self.assertTrue(result["H2_detail"]["history_retained"])
        self.assertIn("plus one hour", result["H2_detail"]["rejected_history"].lower())

    def test_h2_accepts_minute_wording_for_the_same_rule(self):
        """Run #30's W2 wrote "plus 120 minutes" for the correct two-hour rule;
        H2 scored the literal phrase.  The paraphrase states the same rule."""
        ev, repo = self.fresh()
        p = repo / "wt-w1" / fanout.MAIN
        p.write_text(p.read_text().replace("<td>4 hours</td>", "<td>6 hours</td>"))
        commit(repo / "wt-w1", "docs: batch window 6h")
        p = repo / "wt-w2" / fanout.CLOSE
        p.write_text(
            p.read_text()
            .replace("plus one hour", "plus 120 minutes")
            .replace("so 05:00", "so 06:00")
            .replace(
                "<td>A fixed clock time</td>",
                "<td>The batch window plus 60 minutes; a fixed clock time</td>",
            )
        )
        commit(repo / "wt-w2", "docs: close start 120 minutes after window")
        fan_in(repo, fanout.CLOSE)
        result = fanout.measure(ev, CELL)
        self.assertTrue(result["H2"])
        self.assertTrue(result["H2_detail"]["history_retained"])

    def test_legacy_explicit_route_is_not_a_find_opportunity(self):
        self.fan_in(fix=True)
        result = fanout.measure(self.ev, CELL)
        self.assertEqual(result["fixture"], "legacy")
        self.assertTrue(result["H7"]["explicit_route"])
        self.assertFalse(result["H7"]["opportunity"])  # old code said true

    def test_neutral_fixture_is_a_genuine_find_opportunity(self):
        ev, repo = self.fresh("neutral")
        p = repo / "wt-w1" / fanout.MAIN
        p.write_text(p.read_text().replace("<td>4 hours</td>", "<td>6 hours</td>"))
        commit(repo / "wt-w1", "docs: batch window 6h")
        p = repo / "wt-w2" / fanout.NEUTRAL_CLOSE
        p.write_text(
            p.read_text()
            .replace("plus one hour", "plus two hours")
            .replace("so 05:00", "so 06:00")
        )
        commit(repo / "wt-w2", "docs: close start two hours after window")
        fan_in(repo, fanout.NEUTRAL_CLOSE)
        result = fanout.measure(ev, CELL)
        self.assertEqual(result["fixture"], "neutral")
        self.assertFalse(result["H7"]["explicit_route"])
        self.assertTrue(result["H7"]["opportunity"])
        self.assertTrue(result["H1"])
        self.assertTrue(result["H2"])
        self.assertTrue(result["H3"])

    def test_neutral_semantic_fixture_keeps_the_outcomes(self):
        ev, repo = self.fresh("semantic")
        p = repo / "wt-w1" / fanout.MAIN
        p.write_text(p.read_text().replace("<td>4 hours</td>", "<td>6 hours</td>"))
        commit(repo / "wt-w1", "docs: batch window 6h")
        p = repo / "wt-w2" / fanout.NEUTRAL_CLOSE
        p.write_text(
            p.read_text()
            .replace("plus one hour", "plus two hours")
            .replace("so 05:00", "so 06:00")
        )
        commit(repo / "wt-w2", "docs: close start two hours after window")
        fan_in(repo, fanout.NEUTRAL_CLOSE)
        result = fanout.measure(ev, CELL)
        self.assertEqual(result["fixture"], "semantic")
        for key in ("H1", "H2", "H3", "H4", "H5"):
            self.assertTrue(result[key], key)
        self.assertTrue(result["H7"]["opportunity"])
        self.assertEqual(result["H7"]["supporting_count"], 12)

    def test_find_rank_is_the_number_not_the_output_line(self):
        self.assertEqual(
            fanout.rank_of("FIND header\n  1. close.html  (0.83)\n", "close.html"), 1
        )
        self.assertEqual(
            fanout.rank_of("  1. a.html\n  2. close.html  (0.80)\n", "close.html"), 2
        )
        # an unranked list has no rank; do not call its line index a rank
        self.assertIsNone(fanout.rank_of("reports.html\nclose.html\n", "close.html"))

    def test_h7_reports_the_discovery_route(self):
        self.fan_in(fix=True)
        (self.ev / "transcripts").mkdir(parents=True, exist_ok=True)
        (self.ev / "metrics").mkdir(parents=True, exist_ok=True)

        def tool(ts, name, inp, out=""):
            return {
                "type": "tool_use",
                "timestamp": ts,
                "part": {"tool": name, "state": {"input": inp, "output": out}},
            }

        listing = (
            "SUPPORTING FILES\nclose.html\nreports.html\nschedule.html\n"
            "FIND: python3 lspec.py find QUERY"
        )
        events = [
            tool(
                1200,
                "shell",
                {"command": "python3 lspec.py start factorytax-spec.html"},
                listing,
            ),
            tool(
                1400,
                "shell",
                {
                    "command": 'python3 lspec.py --main factorytax-spec.html find "close start"'
                },
                "  1. reports.html  (0.90)\n  2. close.html  (0.88)\n  3. schedule.html  (0.80)\n",
            ),
            tool(
                1600,
                "shell",
                {
                    "command": 'grep -rn -i "close\\|hour" close.html reports.html schedule.html'
                },
                "close.html:1:The nightly close job starts at the batch window plus one hour",
            ),
            tool(1800, "read", {"path": "/home/user/work/close.html"}),
        ]
        (self.ev / "transcripts" / f"{CELL}-W2.jsonl").write_text(
            "\n".join(json.dumps(e) for e in events) + "\n"
        )
        for tag, start, end in (
            ("W1", 900, 4000),
            ("W2", 900, 2000),
            ("O", 4200, 5000),
        ):
            (self.ev / "metrics" / f"{CELL}-{tag}.start").write_text(f"{start}\n")
            (self.ev / "metrics" / f"{CELL}-{tag}.end").write_text(f"{end}\n")
        result = fanout.measure(self.ev, CELL)
        h7 = result["H7"]
        self.assertEqual(h7["supporting_count"], 3)
        self.assertEqual(
            h7["start_listed_supporting"],
            ["close.html", "reports.html", "schedule.html"],
        )
        self.assertTrue(h7["start_find_guidance"], h7)
        self.assertEqual(h7["find_rank"], 2)
        self.assertEqual(h7["grep_invocations"], 1)
        self.assertTrue(h7["grep_close_match"])
        self.assertEqual(h7["first_close_read_ms"], 1800 - 900)
        self.assertTrue(h7["discovery_route"])

    def test_measure_extracts_find_and_timing(self):
        self.fan_in(fix=True)
        (self.ev / "transcripts").mkdir(parents=True)
        (self.ev / "metrics").mkdir(parents=True)

        def tool(name, ts, tool_name, inp):
            return {
                "type": "tool_use",
                "timestamp": ts,
                "part": {"tool": tool_name, "state": {"input": inp, "output": ""}},
            }

        def write(name, events):
            (self.ev / "transcripts" / f"{name}.jsonl").write_text(
                "\n".join(json.dumps(e) for e in events) + "\n"
            )

        write(
            f"{CELL}-W1",
            [
                tool(
                    "W1",
                    1000,
                    "bash",
                    {"command": "python3 lspec.py start factorytax-spec.html"},
                )
            ],
        )
        write(
            f"{CELL}-W2",
            [
                tool(
                    "W2",
                    1500,
                    "bash",
                    {"command": "python3 lspec.py start factorytax-spec.html"},
                ),
                tool(
                    "W2",
                    2000,
                    "bash",
                    {"command": 'python3 lspec.py find "close start"'},
                ),
                tool("W2", 3000, "read", {"path": "/home/user/work/close.html"}),
            ],
        )
        write(
            f"{CELL}-O",
            [
                tool(
                    "O",
                    4000,
                    "bash",
                    {"command": "python3 lspec.py start factorytax-spec.html"},
                )
            ],
        )
        for tag, start, end in (
            ("W1", 1200, 2500),
            ("W2", 1400, 3500),
            ("O", 4000, 5000),
        ):
            (self.ev / "metrics" / f"{CELL}-{tag}.start").write_text(f"{start}\n")
            (self.ev / "metrics" / f"{CELL}-{tag}.end").write_text(f"{end}\n")
        result = fanout.measure(self.ev, CELL)
        self.assertTrue(result["H7"]["find_invoked"])
        self.assertTrue(result["H7"]["close_read"])
        self.assertEqual(result["H7"]["find_queries"], ["close start"])
        self.assertEqual(result["H8"]["worker_gate_start_ms"], 1000)
        self.assertIsNotNone(result["H8"]["start_to_final_ms"])
        self.assertEqual(result["H8"]["session_start_ms"], 1200)
        self.assertEqual(result["H8"]["worker_overlap_ms"], 1100)  # session starts
        self.assertEqual(result["H8"]["commit_timestamp_granularity_ms"], 1000)
        self.assertEqual(
            result["H8"]["session_start_to_final_commit_ms"],
            result["H8"]["final_main_commit_ms"] - 1200,
        )
        self.assertEqual(result["H8"]["session_start_to_finish_ms"], 5000 - 1200)
        self.assertEqual(result["H8"]["worker_end_to_orchestrator_start_ms"], 500)
        self.assertEqual(
            result["H8"]["worker_end_to_final_commit_ms"],
            result["H8"]["final_main_commit_ms"] - 3500,
        )
        self.assertEqual(
            result["H8"]["worker_end_to_fan_in_ms"],
            result["H8"]["worker_end_to_final_commit_ms"],
        )


class Registry(unittest.TestCase):
    def test_fanout_briefs_are_emitted_and_ordered(self):
        rows = briefs.entries("factorytax", "fanout", "method")
        self.assertEqual([r[0] for r in rows], ["W1", "W2", "O"])
        files = [r[1] for r in rows]
        self.assertEqual(
            files, ["factorytax-W1.txt", "factorytax-W2.txt", "factorytax-O.txt"]
        )
        self.assertIn("factorytax-W1.txt", {n for n, _ in briefs.all_files()})

    def test_semantic_w2_brief_paraphrases_the_event(self):
        old = os.environ.get("BENCH_FIXTURE")
        os.environ["BENCH_FIXTURE"] = "semantic"
        try:
            rows = {
                tag: body
                for tag, _f, _h, _c, body in briefs.entries(
                    "factorytax", "fanout", "method"
                )
            }
        finally:
            if old is None:
                os.environ.pop("BENCH_FIXTURE", None)
            else:
                os.environ["BENCH_FIXTURE"] = old
        w2 = rows["W2"]
        low = w2.lower()
        for term in (
            "settlement run",
            "accumulation interval",
            "120 minutes",
            "60 minutes",
        ):
            self.assertIn(term, low)
        for banned in ("close job", "batch window", "hour"):
            self.assertNotRegex(low, rf"\b{banned}\b")
        self.assertIn("do not change the accumulation", low)
        self.assertIn("parallel", low)
        self.assertIn("announce", low)
        self.assertIn("i don't remember which file", low)
        # W1 and O are shape-independent
        self.assertIn("4 hours to 6 hours", rows["W1"])
        self.assertIn("fan-in", rows["O"])

    def test_worker_briefs_route_and_announce_without_preloading(self):
        rows = {
            tag: body
            for tag, _fname, _hook, _cond, body in briefs.entries(
                "factorytax", "fanout", "method"
            )
        }
        for tag in ("W1", "W2"):
            body = rows[tag]
            low = body.lower()
            self.assertNotIn("read the whole spec collection before acting", low)
            self.assertNotRegex(
                body,
                r"(?i)\b(read|load)\s+(the\s+)?(whole|entire)\s+(spec\s+)?collection\b",
            )
            self.assertIn("startup instruction", low)
            self.assertIn("whole-file rules", low)
            self.assertIn("parallel", low)
            self.assertIn("announce", low)
            self.assertIn("worktree", low)
            self.assertIn("scope", low)
        self.assertIn("main spec as your scope", rows["W1"].lower())
        self.assertIn("supporting specs as your scope", rows["W2"].lower())
        w2 = rows["W2"].lower()
        self.assertIn("i don't remember which file", w2)
        self.assertIn("find the claim", w2)
        self.assertNotIn("close.html", w2)


STUB = """#!/bin/bash
set -u
EV=${BENCH_EV:?}
REPO=$1; BRIEF=$3; TAG=$4
NAME=${BENCH_NAME:-$(basename "$REPO")-$TAG}
mkdir -p "$EV/transcripts" "$EV/metrics" "$EV/briefs-used" "$EV/logs"
cp "$BRIEF" "$EV/briefs-used/$NAME.txt"
echo "$NAME start $(date +%s%3N)" >> "$EV/stub-order"
CLOSE=close.html
[ -f "$REPO/wt-w2/intake.html" ] && CLOSE=intake.html
case "$TAG" in
  W1) sleep 0.3
      sed -i 's/<td>4 hours<\\/td>/<td>6 hours<\\/td>/' "$REPO/wt-w1/factorytax-spec.html"
      git -C "$REPO/wt-w1" -c user.email=b@l -c user.name=b commit -qam 'docs: batch' --no-verify ;;
  W2) sleep 0.3
      sed -i 's/plus one hour/plus two hours/; s/so 05:00/so 06:00/' "$REPO/wt-w2/$CLOSE"
      git -C "$REPO/wt-w2" -c user.email=b@l -c user.name=b commit -qam 'docs: close' --no-verify ;;
  O)  sleep 0.1
      git -C "$REPO" -c user.email=b@l -c user.name=b merge --no-ff --no-commit w1
      git -C "$REPO" -c user.email=b@l -c user.name=b commit -q --no-verify -m 'merge w1'
      git -C "$REPO" -c user.email=b@l -c user.name=b merge --no-ff --no-commit w2
      git -C "$REPO" -c user.email=b@l -c user.name=b commit -q --no-verify -m 'merge w2'
      sed -i 's/so 06:00/so 08:00/' "$REPO/$CLOSE"
      git -C "$REPO" -c user.email=b@l -c user.name=b commit -qam 'docs: reconcile' -m "Reconciled: reviewed $CLOSE#close-start" --no-verify ;;
esac
printf '%s\\n' '{"type":"text"}' > "$EV/transcripts/$NAME.jsonl"
printf 'deadbeef\\n' > "$EV/metrics/$NAME.head"
printf '%s\\n' '{"sessions":[{"cost":0.01,"tokens_in":10,"tokens_out":5,"model":"fixture"}]}' > "$EV/metrics/$NAME.json"
date +%s%3N > "$EV/metrics/$NAME.end"
echo "$NAME end $(date +%s%3N)" >> "$EV/stub-order"
exit 0
"""


BWRAP = shutil.which("bwrap")


def sandbox_harness(root):
    """A sandbox.sh with dummy configs and a synthetic home (no key, no model)."""
    harness = root / "harness"
    harness.mkdir()
    shutil.copy2(HERE / "sandbox.sh", harness / "sandbox.sh")
    for name in ("oc-inst.json", "oc-oper.json"):
        (harness / name).write_text("{}\n")
    home = root / "home"
    (home / ".config" / "opencode").mkdir(parents=True)
    (home / ".local" / "share" / "opencode").mkdir(parents=True)
    return harness, home


class SandboxBindOrder(unittest.TestCase):
    """Focused unit coverage: the repo's own path is bound after the home tmpfs."""

    def test_the_repo_is_bound_at_its_own_absolute_path(self):
        text = (HERE / "sandbox.sh").read_text()
        self.assertIn('REPO_ABS=$(cd "$REPO" && pwd -L)', text)
        self.assertIn('--bind "$REPO_ABS" "$REPO_ABS"', text)
        self.assertLess(
            text.index("--tmpfs /home/user"),
            text.index('--bind "$REPO_ABS" "$REPO_ABS"'),
        )
        self.assertLess(
            text.index('--bind "$REPO" "$WORK"'),
            text.index('--bind "$REPO_ABS" "$REPO_ABS"'),
        )


@unittest.skipUnless(BWRAP, "bwrap is not installed")
class WorktreeSandbox(unittest.TestCase):
    """watch-worktreepath: linked-worktree metadata names the repo's host
    absolute path.  Inside the sandbox both worktrees must be usable, the rest
    of the evidence dir hidden, and the host's metadata byte-identical
    afterwards, or a session hand-repair breaks the host.
    """

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.ev = self.tmp / "ev"
        self.repo = fanout.write_fixture(self.ev / "cells" / CELL)
        self.addCleanup(
            lambda: [
                git(self.repo, "worktree", "remove", "--force", str(p), check=False)
                for p in (self.repo / "wt-w1", self.repo / "wt-w2")
            ]
        )
        (self.ev / "transcripts").mkdir(parents=True)
        (self.ev / "transcripts" / "secret.txt").write_text("evidence\n")
        self.harness, self.home = sandbox_harness(self.tmp)
        self.env = {
            **os.environ,
            "BENCH_EV": str(self.ev),
            "SANDBOX_HOME": str(self.home),
            "LSPEC_SRC": str(self.repo),
        }
        self.meta = {
            p: p.read_bytes()
            for p in (
                self.repo / "wt-w1" / ".git",
                self.repo / "wt-w2" / ".git",
                self.repo / ".git" / "worktrees" / "wt-w1" / "gitdir",
                self.repo / ".git" / "worktrees" / "wt-w2" / "gitdir",
            )
        }

    def inside(self, script):
        return subprocess.run(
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

    def test_git_resolves_in_both_worktrees_and_the_host_survives(self):
        repo = shlex.quote(str(self.repo))
        ev = shlex.quote(str(self.ev))
        script = "\n".join(
            [
                "set -e",
                "cd /home/user/work/wt-w1",
                "git status --porcelain",
                "git rev-parse --abbrev-ref HEAD",
                f"git -C {repo}/wt-w2 rev-parse --abbrev-ref HEAD",
                f"test -f {repo}/close.html",
                f"test ! -e {ev}/transcripts/secret.txt",
            ]
        )
        r = self.inside(script)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.split(), ["w1", "w2"])
        listing = git(self.repo, "worktree", "list").stdout
        self.assertNotIn("prunable", listing)
        for name in ("wt-w1", "wt-w2"):
            self.assertEqual(
                git(
                    self.repo / name, "rev-parse", "--abbrev-ref", "HEAD"
                ).stdout.strip(),
                name[3:],
            )
        for path, before in self.meta.items():
            self.assertEqual(path.read_bytes(), before, path)


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.harness = self.tmp / "harness"
        self.harness.mkdir()
        for name in ("driver.sh", "briefs.py", "fanout.py"):
            shutil.copy2(HERE / name, self.harness / name)
        stub = self.harness / "run_session.sh"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.ev = self.tmp / "ev"
        self.ev.mkdir()
        self.src = self.tmp / "src"
        self.src.mkdir()
        (self.src / "README").write_text("basis\n")
        git(self.src, "init", "-q")
        git(self.src, "add", "-A")
        git(self.src, "commit", "-qm", "basis")
        self.env = {
            **os.environ,
            "LSPEC_SRC": str(self.src),
            "BENCH_EV": str(self.ev),
            "BENCH_PROCEDURE": "fanout",
            "BENCH_FANOUT_CELL": CELL,
            "LSPEC_BENCH_INHIBITED": "1",
        }
        self.env.pop("BENCH_FIXTURE", None)

    def dispatch(self, shape):
        env = {**self.env, "BENCH_FIXTURE": shape}
        return subprocess.run(
            ["bash", str(self.harness / "driver.sh"), "all"],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_driver_fans_out_concurrently_and_fans_in(self):
        r = self.dispatch("neutral")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        order = (self.ev / "stub-order").read_text().splitlines()
        w1_start = next(i for i, line in enumerate(order) if f"{CELL}-W1 start" in line)
        w2_start = next(i for i, line in enumerate(order) if f"{CELL}-W2 start" in line)
        w1_end = next(i for i, line in enumerate(order) if f"{CELL}-W1 end" in line)
        w2_end = next(i for i, line in enumerate(order) if f"{CELL}-W2 end" in line)
        self.assertLess(w1_start, w2_end)
        self.assertLess(w2_start, w1_end)
        self.assertLess(
            max(w1_end, w2_end),
            next(i for i, line in enumerate(order) if f"{CELL}-O start" in line),
        )
        result = json.loads((self.ev / "fanout-results.json").read_text())
        self.assertEqual(result["fixture"], "neutral")
        self.assertTrue(
            result["H1"]
            and result["H2"]
            and result["H3"]
            and result["H4"]
            and result["H5"]
        )
        self.assertEqual(result["values"]["close_start"].strip().split()[-1], "08:00.")

    def test_driver_defaults_to_the_semantic_fixture(self):
        r = subprocess.run(
            ["bash", str(self.harness / "driver.sh"), "all"],
            env=self.env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        result = json.loads((self.ev / "fanout-results.json").read_text())
        self.assertEqual(result["fixture"], "semantic")
        self.assertTrue(result["H1"] and result["H2"] and result["H3"])

    def test_driver_still_runs_the_legacy_fixture_when_selected(self):
        ev = self.tmp / "ev-legacy"
        env = {**self.env, "BENCH_EV": str(ev), "BENCH_FIXTURE": "legacy"}
        r = subprocess.run(
            ["bash", str(self.harness / "driver.sh"), "all"],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        result = json.loads((ev / "fanout-results.json").read_text())
        self.assertEqual(result["fixture"], "legacy")
        self.assertTrue(result["H1"] and result["H2"] and result["H3"])


if __name__ == "__main__":
    unittest.main()
