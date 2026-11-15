"""watch-partial: a deck restarted mid-run re-runs no completed session, skips
no incomplete one, and does not re-execute a done slot's premise (dl-completion,
diag-staging). Drives driver.sh's real deck phase against a stub runner and stub
cells: no model, no sandbox, no cost. The stub writes the same artifacts
run_session.sh does (transcript, delivered brief, end-of-session HEAD stamp), so
the resume decision is exercised where it lives.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]

CELLS = [f"{s}-{n}" for s in ("ae86", "factorytax") for n in (1, 2, 3)] + [
    f"{s}-base-{n}" for s in ("ae86", "factorytax") for n in (1, 2, 3)
]

# stand-in for run_session.sh: `all` completes every slot; `tags` completes the
# tags listed in stub-done and leaves the rest cut after a tool part, the shape
# of a deck interrupted mid-run.
STUB = """#!/bin/bash
set -u
EV=${BENCH_EV:?}
REPO=$1; BRIEF=$3; TAG=$4
NAME=$(basename "$REPO")-$TAG
echo "$NAME" >> "$EV/stub-calls.log"
mkdir -p "$EV/transcripts" "$EV/metrics" "$EV/briefs-used"
cp "$BRIEF" "$EV/briefs-used/$NAME.txt"
complete=0
if [ "$(cat "$EV/stub-mode")" = all ]; then complete=1
elif grep -qx "$TAG" "$EV/stub-done" 2>/dev/null; then complete=1; fi
if [ "$complete" = 1 ]; then
  printf '{"type":"text"}\\n' > "$EV/transcripts/$NAME.jsonl"
  printf 'deadbeef\\n' > "$EV/metrics/$NAME.head"
  printf '{"sessions":[{"cost":0.0}]}\\n' > "$EV/metrics/$NAME.json"
else
  printf '{"type":"text"}\\n{"type":"tool_use"}\\n' > "$EV/transcripts/$NAME.jsonl"
fi
exit 0
"""


class DeckResume(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.harness = self.tmp / "harness"
        self.harness.mkdir()
        for name in ("driver.sh", "briefs.py"):
            shutil.copy2(HERE / name, self.harness / name)
        shutil.copytree(HERE / "staging", self.harness / "staging")
        stub = self.harness / "run_session.sh"
        stub.write_text(STUB)
        stub.chmod(0o755)
        self.ev = self.tmp / "ev"
        self.ev.mkdir()
        self.src = self.tmp / "src"
        self.src.mkdir()
        (self.src / "README").write_text("basis\n")
        self.git(self.src, "init", "-q")
        self.git(self.src, "add", "-A")
        self.git(self.src, "commit", "-qm", "basis")
        self.env = {
            **os.environ,
            "LSPEC_SRC": str(self.src),
            "BENCH_EV": str(self.ev),
            "LSPEC_BENCH_INHIBITED": "1",
            "BENCH_HELDOUT": "1",
        }
        for cell in CELLS:
            self.cell(cell)
        subprocess.run(
            [
                sys.executable,
                str(self.harness / "briefs.py"),
                "emit-all",
                str(self.ev / "briefs"),
            ],
            check=True,
            capture_output=True,
        )

    def git(self, repo, *args):
        subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.email=bench@local",
                "-c",
                "user.name=bench",
                *args,
            ],
            check=True,
            capture_output=True,
        )

    def cell(self, name):
        """A stub cell: the O3b staging premise and the O4 edit target exist."""
        repo = self.ev / "cells" / name
        (repo / "calc").mkdir(parents=True)
        (repo / "factorytax").mkdir()
        (repo / "calc" / "fitment.py").write_text("OIL_PAN_DEPTH_MM = 180.0\n")
        (repo / "factorytax" / "shifts.py").write_text("NIGHT_MULT = 1.25\n")
        self.git(repo, "init", "-q")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", "baseline")

    def deck(self, done):
        """Drive the deck once; `done` names the tags the stub completes, or
        None to complete every slot."""
        (self.ev / "stub-mode").write_text("all" if done is None else "tags")
        (self.ev / "stub-done").write_text("".join(f"{t}\n" for t in (done or ())))
        calls = self.ev / "stub-calls.log"
        if calls.exists():
            calls.unlink()
        r = subprocess.run(
            ["bash", str(self.harness / "driver.sh"), "deck"],
            env=self.env,
            capture_output=True,
            text=True,
        )
        seen = set(calls.read_text().split()) if calls.exists() else set()
        return r, seen

    def test_a_restarted_deck_skips_done_and_reruns_incomplete(self):
        r1, calls1 = self.deck(["O1", "O2"])
        # the half deck cannot pass its end-of-deck route check
        self.assertNotEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertIn("ae86-1-O1", calls1)
        self.assertTrue((self.ev / "metrics" / "ae86-1-O1.head").exists())
        self.assertFalse((self.ev / "metrics" / "ae86-1-O3.head").exists())

        r2, calls2 = self.deck(None)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        progress = (self.ev / "driver-progress.log").read_text()
        for cell in ("ae86-1", "factorytax-1"):
            for tag in ("O1", "O2"):
                self.assertNotIn(f"{cell}-{tag}", calls2, f"{cell} {tag} re-ran")
                self.assertIn(f"{cell} {tag} skipped (done)", progress)
        # every incomplete slot re-ran, its cut transcript quarantined
        for tag in ("O3", "O3b", "O4", "O5", "O6", "O7", "O8", "O9", "O10", "W1"):
            self.assertIn(f"ae86-1-{tag}", calls2, tag)
        self.assertTrue((self.ev / "transcripts" / "ae86-1-O3.jsonl.partial").exists())
        self.assertTrue((self.ev / "metrics" / "ae86-1-O3.head").exists())

    def test_a_done_slots_premise_is_not_restaged(self):
        """The O4 hook edits a value; once a later session has changed that line,
        the old hook aborted the resumed deck on a done slot. A done slot is not
        restaged, and the tree keeps what the later session wrote."""
        r1, _ = self.deck(["O1", "O2", "O3", "O3b", "O4"])
        self.assertNotEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        fit = self.ev / "cells" / "ae86-1" / "calc" / "fitment.py"
        self.assertIn("OIL_PAN_DEPTH_MM = 172.0", fit.read_text())
        # what a later session on that file leaves behind
        fit.write_text("OIL_PAN_DEPTH_MM = 168.0  # measured by a later brief\n")

        r2, calls2 = self.deck(None)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        progress = (self.ev / "driver-progress.log").read_text()
        self.assertNotIn("FATAL O4 staging failed", progress)
        self.assertNotIn("ae86-1-O4", calls2)
        self.assertIn("ae86-1 O4 skipped (done)", progress)
        self.assertIn("OIL_PAN_DEPTH_MM = 168.0", fit.read_text())

    def test_a_probe_slot_is_not_restaged_when_done(self):
        """The probe path has the same shape: a done slot owes only its recorded
        outcome, never a restage that would undo the cut it made."""
        probe = (
            (HERE / "driver.sh")
            .read_text()
            .split("probe_cell()", 1)[1]
            .split("probe_deck()", 1)[0]
        )
        self.assertIn('if tdone "$cell-$TAG"; then', probe)
        self.assertLess(
            probe.index('if tdone "$cell-$TAG"; then'), probe.index('probe.py" stage')
        )
        self.assertLess(
            probe.index('if tdone "$cell-$TAG"; then'), probe.index('probe.py" setup')
        )


if __name__ == "__main__":
    unittest.main()
