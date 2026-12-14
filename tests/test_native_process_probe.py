"""Deterministic tests for native_process_probe.py.

No Windows host, no network, no model session.  The checks cover the command
boundary used by ``--mode windows-ssh``, the GIT_TRACE2_EVENT parser, the gate
answer and owed-review parsers, evidence/fixture refusal, and one real local
three-worker / O replay driven entirely by fresh Python processes.  The replay
is skipped when no clean live-spec checkout is available.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import native_process_probe as npp  # noqa: E402


def find_src():
    candidates = []
    env = os.environ.get("LSPEC_SRC")
    if env:
        candidates.append(Path(env))
    candidates += [HERE.parent / "live-spec", HERE.parent.parent]
    for path in candidates:
        if (path / "lspec.py").is_file() and (path / "live-spec.html").is_file():
            return path.resolve()
    return None


SRC = find_src()


def git(repo, *args, check=True):
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=check
    )


def ssh_args(shell="bash", remote_root="C:/probe"):
    return npp.parse_args(
        [
            "--mode",
            "windows-ssh",
            "--evidence",
            "/home/user/evidence",
            "--ssh-host",
            "win.example",
            "--ssh-user",
            "alice",
            "--ssh-port",
            "2222",
            "--ssh-identity",
            "/keys/probe",
            "--ssh-option",
            "StrictHostKeyChecking=no",
            "--remote-lspec-src",
            "C:/src/live-spec",
            "--remote-evidence",
            "C:/evidence",
            "--remote-root",
            remote_root,
            "--remote-shell",
            shell,
        ]
    )


class Trace2ParserTests(unittest.TestCase):
    def test_counts_git_processes_hook_children_and_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            events = [
                {
                    "event": "start",
                    "sid": "probe-run/one",
                    "time": "2026-12-12T10:00:00.000000Z",
                    "argv": ["git", "status"],
                },
                {
                    "event": "child_start",
                    "sid": "probe-run/one",
                    "child_id": 1,
                    "child_class": "hook",
                    "hook_name": "pre-commit",
                    "time": "2026-12-12T10:00:00.100000Z",
                    "argv": ["hooks/pre-commit"],
                },
                {
                    "event": "child_exit",
                    "sid": "probe-run/one",
                    "child_id": 1,
                    "time": "2026-12-12T10:00:00.350000Z",
                },
                {
                    "event": "start",
                    "sid": "probe-run/one/two",
                    "time": "2026-12-12T10:00:01.000000Z",
                    "argv": ["git", "fetch", "origin"],
                },
            ]
            path.write_text(
                "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
            )
            parsed = npp.parse_trace2(path)
        self.assertEqual(parsed["events"], 4)
        self.assertEqual(parsed["git_processes"], 2)
        self.assertEqual(parsed["git_children"], 1)
        self.assertEqual(parsed["hook_children"], 1)
        self.assertEqual(parsed["max_sid_depth"], 2)
        self.assertEqual(parsed["error"], None)
        self.assertEqual(parsed["network"], [["git", "fetch", "origin"]])
        self.assertEqual(len(parsed["hook_spans"]), 1)
        self.assertEqual(parsed["hook_spans"][0]["name"], "pre-commit")
        self.assertAlmostEqual(parsed["hook_spans"][0]["duration_s"], 0.25)

    def test_tolerates_garbage_and_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            path.write_text("not-json\n\n", encoding="utf-8")
            parsed = npp.parse_trace2(path)
            missing = npp.parse_trace2(Path(tmp) / "nope.jsonl")
        self.assertEqual(parsed["events"], 0)
        self.assertEqual(missing["events"], 0)
        self.assertIsNotNone(missing["error"])


class OutputParserTests(unittest.TestCase):
    def test_review_owed_accepts_both_printed_forms(self):
        self.assertEqual(npp.review_owed("REVIEW OWED (2)"), 2)
        self.assertEqual(npp.review_owed("REVIEW OWED main.html#claim"), 1)
        self.assertEqual(npp.review_owed("REVIEW OWED: 3 owed"), 3)
        self.assertEqual(npp.review_owed("REVIEW OWED: none"), 0)
        self.assertEqual(npp.review_owed("REVIEW OWED: 0"), 0)
        self.assertEqual(npp.review_owed("all clear"), 0)

    def test_following_id_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "f.html"
            path.write_text('<p id="a"></p><p id="b"></p>', encoding="utf-8")
            self.assertEqual(npp.following_id(path, "a"), "b")
            with self.assertRaises(npp.ProbeError):
                npp.following_id(path, "b")
            with self.assertRaises(npp.ProbeError):
                npp.following_id(path, "missing")

    def test_answer_for_each_supported_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "f.html").write_text(
                '<p id="a"></p><p id="b"></p>', encoding="utf-8"
            )
            read = npp.answer_for(
                "read",
                "read f.html whole\nprobe: the id'd element that directly follows #a "
                "in document order",
                repo,
            )
            self.assertEqual(read, ["--answer", "read-whole", "--ref", "b"])
            self.assertEqual(
                npp.answer_for("neighbor", "[neighbor] main.html#claim", repo),
                ["--answer", "holds"],
            )
            self.assertEqual(
                npp.answer_for("watched", "[watched] watch-x", repo),
                ["--answer", "none"],
            )
            self.assertEqual(
                npp.answer_for("decided", "[decided] dl-x", repo),
                ["--answer", "none"],
            )
            described = npp.answer_for(
                "described",
                "[described] how is main.html#claim disposed?",
                repo,
            )
            self.assertEqual(
                described[:4], ["--answer", "retained", "--ref", "main.html#claim"]
            )
            self.assertEqual(
                npp.answer_for(
                    "cross-parent",
                    "[cross-parent] motor.html#power",
                    repo,
                ),
                [
                    "--answer",
                    "holds",
                    "--reason",
                    "the claim and the motor rating agree in the candidate",
                ],
            )

    def test_answer_for_refuses_an_unknown_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(npp.ProbeError):
                npp.answer_for("brand-new-item", "", Path(tmp))


class StartSpanTests(unittest.TestCase):
    def test_start_rc_is_required_while_reconcile_and_review_may_be_nonzero(self):
        records = [SimpleNamespace(name=name, rc=0) for name in npp.START_SPANS]
        records += [
            SimpleNamespace(name="w1-reconcile", rc=1),
            SimpleNamespace(name="o-review", rc=1),
            SimpleNamespace(name="w2-commit-ungated", rc=0),
        ]
        self.assertTrue(npp.start_spans_ok(records))
        next(r for r in records if r.name == "o-start-review-owed").rc = 1
        self.assertFalse(npp.start_spans_ok(records))

    def test_missing_start_span_is_not_clean(self):
        records = [SimpleNamespace(name=name, rc=0) for name in npp.START_SPANS[:-1]]
        self.assertFalse(npp.start_spans_ok(records))

    def test_overall_pass_requires_start_spans_clean(self):
        runner = SimpleNamespace(
            evidence=Path("/evidence"),
            fixture=Path("/fixture"),
            python="python",
            records=[],
        )
        summary = npp.summarize(
            runner,
            {
                "path": Path("/src"),
                "commit": "0" * 40,
                "lspec_py_sha256": "0" * 64,
                "main_html_sha256": "0" * 64,
                "has_announce": True,
                "has_claim": True,
                "has_board": True,
            },
            {"base_commit": "0" * 40, "branches": {}},
            {},
            {},
            {"start_spans_clean": False},
        )
        self.assertFalse(summary["overall_pass"])


class EvidenceAndFixtureTests(unittest.TestCase):
    def test_evidence_must_be_persistent_and_outside_the_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "evidence"
            with self.assertRaises(npp.ProbeError):
                npp.validate_evidence_dir(path, [], allow_temp=False)
            repo = Path(tmp) / "repo"
            repo.mkdir()
            with self.assertRaises(npp.ProbeError):
                npp.validate_evidence_dir(repo / "evidence", [repo], allow_temp=True)
            self.assertEqual(
                npp.validate_evidence_dir(path, [], allow_temp=True), path.resolve()
            )

    def test_ssh_command_boundary_has_parameters_not_credentials(self):
        args = npp.parse_args(
            [
                "--mode",
                "windows-ssh",
                "--evidence",
                "/home/user/evidence",
                "--ssh-host",
                "win.example",
                "--ssh-user",
                "alice",
                "--ssh-port",
                "2222",
                "--ssh-identity",
                "/keys/probe",
                "--ssh-option",
                "StrictHostKeyChecking=no",
                "--remote-lspec-src",
                "C:/src/live-spec",
                "--remote-evidence",
                "C:/evidence",
                "--remote-root",
                "C:/probe",
            ]
        )
        base = npp._ssh_base(args)
        self.assertEqual(
            base,
            [
                "ssh",
                "-p",
                "2222",
                "-i",
                "/keys/probe",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=no",
                "alice@win.example",
            ],
        )
        scp = npp.scp_command(args, "summary.json", "C:/evidence/summary.json")
        self.assertIn("-P", scp)
        self.assertEqual(scp[-1], "alice@win.example:C:/evidence/summary.json")
        remote = npp.remote_command(args)
        self.assertIn("C:/probe/native_process_probe.py", remote)
        self.assertIn("--remote-run", remote)
        self.assertNotIn("password", " ".join(scp + [remote]).lower())

    def test_scp_upload_and_download_use_explicit_directions(self):
        args = ssh_args()
        upload = npp.scp_command(
            args,
            "native_process_probe.py",
            "C:/probe/native_process_probe.py",
            direction="upload",
        )
        self.assertEqual(
            upload[-2:],
            [
                "native_process_probe.py",
                "alice@win.example:C:/probe/native_process_probe.py",
            ],
        )
        download = npp.scp_command(
            args,
            "C:/evidence/summary.json",
            "/home/user/evidence/summary.json",
            direction="download",
        )
        self.assertEqual(
            download[-2:],
            [
                "alice@win.example:C:/evidence/summary.json",
                "/home/user/evidence/summary.json",
            ],
        )
        # The remote source must never be mistaken for a local one (scp would
        # read the drive letter as a host).
        self.assertNotEqual(download[-2], "C:/evidence/summary.json")
        recursive = npp.scp_command(
            args,
            "C:/evidence/trace2",
            "/home/user/evidence/trace2-remote",
            direction="download",
            recursive=True,
        )
        self.assertIn("-r", recursive)
        self.assertEqual(recursive[-2], "alice@win.example:C:/evidence/trace2")
        normalized = npp.scp_command(
            args,
            r"C:\evidence\summary.json",
            "/home/user/evidence/summary.json",
            direction="download",
        )
        self.assertEqual(normalized[-2], "alice@win.example:C:/evidence/summary.json")
        with self.assertRaises(npp.ProbeError):
            npp.scp_command(args, "a", "b", direction="sideways")

    def test_remote_command_supports_posix_and_cmd_shells(self):
        bash = npp.remote_command(ssh_args("bash"))
        self.assertTrue(bash.startswith("bash -lc "))
        self.assertIn("C:/probe/native_process_probe.py", bash)
        self.assertIn("--remote-run", bash)

        spaced = npp.remote_command(ssh_args("bash", "C:/Program Files/probe"))
        self.assertIn("Program Files", spaced)
        self.assertIn("C:/Program Files/probe/native_process_probe.py", spaced)

        cmd = npp.remote_command(ssh_args("cmd"))
        self.assertTrue(cmd.startswith("cmd /c "))
        self.assertNotIn(" -lc ", cmd)
        self.assertIn("--remote-run", cmd)

        spaced_cmd = npp.remote_command(ssh_args("cmd", "C:/Program Files/probe"))
        self.assertIn('"C:/Program Files/probe/native_process_probe.py"', spaced_cmd)

        cmd_exe = npp.remote_command(ssh_args("C:/Windows/System32/cmd.exe"))
        self.assertTrue(cmd_exe.startswith("C:/Windows/System32/cmd.exe /c "))

        mkdir = npp.remote_mkdir_command(ssh_args("cmd"), "C:/probe")
        self.assertTrue(mkdir.startswith("cmd /c "))
        self.assertIn("if not exist", mkdir)
        posix_mkdir = npp.remote_mkdir_command(ssh_args("bash"), "C:/probe")
        self.assertTrue(posix_mkdir.startswith("bash -lc "))
        self.assertIn("mkdir -p C:/probe", posix_mkdir)

    def test_unsupported_remote_shell_fails_clearly(self):
        with self.assertRaises(npp.ProbeError) as caught:
            npp.remote_command(ssh_args("powershell"))
        self.assertEqual(caught.exception.exit_code, 2)
        self.assertIn("unsupported --remote-shell", str(caught.exception))

    def test_remote_failure_text_keeps_stdout_and_stderr(self):
        both = subprocess.CompletedProcess(
            ["ssh"], 1, stdout="probe stdout\n", stderr="shell banner\n"
        )
        text = npp.remote_failure_text(both)
        self.assertIn("shell banner", text)
        self.assertIn("probe stdout", text)
        only_stdout = subprocess.CompletedProcess(
            ["ssh"], 1, stdout="useful failure\n", stderr=""
        )
        self.assertIn("useful failure", npp.remote_failure_text(only_stdout))
        long_banner = subprocess.CompletedProcess(
            ["ssh"], 1, stdout="useful failure\n", stderr="banner\n" * 2000
        )
        long_text = npp.remote_failure_text(long_banner)
        self.assertIn("useful failure", long_text)
        self.assertIn("banner", long_text)
        empty = subprocess.CompletedProcess(["ssh"], 1, stdout="", stderr="")
        self.assertEqual(npp.remote_failure_text(empty), "(no output)")

    def test_run_windows_ssh_failure_surfaces_probe_stdout(self):
        args = ssh_args()
        args.no_upload = True
        args.timeout = 1
        result = subprocess.CompletedProcess(
            ["ssh"], 1, stdout="probe stdout\n", stderr="shell banner\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                npp, "validate_evidence_dir", return_value=Path(tmp)
            ), mock.patch.object(npp.subprocess, "run", return_value=result):
                with self.assertRaises(npp.ProbeError) as caught:
                    npp.run_windows_ssh(args)
        self.assertIn("shell banner", str(caught.exception))
        self.assertIn("probe stdout", str(caught.exception))

    def test_successful_remote_run_copies_summary_trace_and_logs(self):
        args = ssh_args()
        args.no_upload = True
        args.timeout = 1
        payload = {
            "probe": {"platform": "Windows-11"},
            "limitations": [],
            "checks": {},
            "overall_pass": True,
        }

        def fake_run(cmd, **kwargs):
            if cmd[0] == "ssh":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="probe stdout\n", stderr=""
                )
            destination = Path(cmd[-1])
            if cmd[-2].endswith("summary.json"):
                destination.write_text(json.dumps(payload), encoding="utf-8")
            elif cmd[-1].endswith("trace2-remote"):
                destination.mkdir(parents=True, exist_ok=True)
                (destination / "000-w1-start.jsonl").write_text("{}\n")
            elif cmd[-1].endswith("logs-remote"):
                destination.mkdir(parents=True, exist_ok=True)
                (destination / "049-o-start-review-owed.err").write_text(
                    "UnicodeEncodeError\n"
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "evidence"
            local.mkdir()
            with mock.patch.object(
                npp, "validate_evidence_dir", return_value=local
            ), mock.patch.object(npp.subprocess, "run", side_effect=fake_run):
                summary = npp.run_windows_ssh(args)
            self.assertEqual(summary["probe"]["mode"], "windows-ssh")
            self.assertEqual(summary["probe"]["platform_remote"], "Windows-11")
            self.assertTrue((local / "summary.json").is_file())
            self.assertTrue((local / "trace2-remote" / "000-w1-start.jsonl").is_file())
            self.assertTrue(
                (local / "logs-remote" / "049-o-start-review-owed.err").is_file()
            )

    def test_failed_remote_run_still_copies_available_logs(self):
        args = ssh_args()
        args.no_upload = True
        args.timeout = 1
        payload = {
            "probe": {"platform": "Windows-11"},
            "limitations": [],
            "checks": {},
            "overall_pass": False,
        }

        def fake_run(cmd, **kwargs):
            if cmd[0] == "ssh":
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="probe stdout\n", stderr="UnicodeEncodeError\n"
                )
            destination = Path(cmd[-1])
            if cmd[-2].endswith("summary.json"):
                destination.write_text(json.dumps(payload), encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            if cmd[-1].endswith("logs-remote"):
                destination.mkdir(parents=True, exist_ok=True)
                (destination / "049-o-start-review-owed.err").write_text(
                    "UnicodeEncodeError\n"
                )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                cmd, 1, stdout="", stderr="trace2 not present\n"
            )

        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / "evidence"
            local.mkdir()
            with mock.patch.object(
                npp, "validate_evidence_dir", return_value=local
            ), mock.patch.object(npp.subprocess, "run", side_effect=fake_run):
                with self.assertRaises(npp.ProbeError) as caught:
                    npp.run_windows_ssh(args)
            self.assertTrue(
                (local / "logs-remote" / "049-o-start-review-owed.err").is_file()
            )
            self.assertIn("copied: summary, logs", str(caught.exception))
            self.assertIn("trace2 not present", str(caught.exception))

    def test_validate_src_refuses_missing_verbs_and_a_dirty_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "hooks").mkdir()
            (src / "lspec.py").write_text(
                "import sys\nprint('usage: lspec start reconcile finish')\n",
                encoding="utf-8",
            )
            git(src, "init", "-q")
            git(src, "config", "user.email", "test@example.com")
            git(src, "config", "user.name", "test")
            git(src, "add", "-A")
            git(src, "commit", "-q", "-m", "seed")
            with self.assertRaises(npp.ProbeError) as caught:
                npp.validate_src(src)
            self.assertEqual(caught.exception.exit_code, 2)
            self.assertIn("review", str(caught.exception))
            (src / "lspec.py").write_text(
                "print('start reconcile finish review')\n", encoding="utf-8"
            )
            with self.assertRaises(npp.ProbeError) as caught:
                npp.validate_src(src)
            self.assertEqual(caught.exception.exit_code, 2)
            self.assertIn("uncommitted changes", str(caught.exception))


@unittest.skipUnless(SRC is not None, "no clean live-spec checkout to replay")
class LocalReplayTests(unittest.TestCase):
    def test_three_worker_and_o_replay_is_fresh_process_and_ordered(self):
        evidence = Path(tempfile.mkdtemp(prefix="native-probe-test-"))
        self.addCleanup(shutil.rmtree, evidence, ignore_errors=True)
        summary = npp.run_local(
            SimpleNamespace(
                lspec_src=str(SRC),
                evidence=str(evidence),
                main_name="main.html",
                timeout=120,
            ),
            mode="test",
            allow_temp=True,
        )
        self.assertTrue(summary["overall_pass"], summary.get("error"))
        self.assertTrue(all(summary["checks"].values()), summary["checks"])
        self.assertTrue(summary["checks"]["start_spans_clean"])
        self.assertFalse(summary["workers"]["w2"]["gated"])
        self.assertTrue(summary["workers"]["w1"]["gated"])
        self.assertTrue(summary["workers"]["w3"]["gated"])
        self.assertGreaterEqual(summary["orchestrator"]["owed_review_observed"], 1)
        self.assertEqual(summary["orchestrator"]["final_review_owed"], 0)
        self.assertEqual(summary["orchestrator"]["final_parents"], 2)
        self.assertTrue(summary["orchestrator"]["final_clean"])
        for hook in ("pre-commit", "commit-msg"):
            self.assertIn(hook, summary["workers"]["w1"]["hooks"])
            self.assertIn(hook, summary["workers"]["w3"]["hooks"])
            self.assertIn(hook, summary["orchestrator"]["hooks"])
        self.assertGreater(summary["totals"]["git_processes"], 0)
        self.assertGreater(summary["totals"]["hook_children"], 0)
        self.assertEqual(summary["totals"]["network"], [])
        cli = [s for s in summary["spans"] if s["kind"] == "cli"]
        self.assertTrue(cli)
        for span in cli:
            self.assertEqual(span["argv"][0], "<python>")
            self.assertTrue(span["argv"][1].endswith("lspec.py"))
        self.assertTrue((evidence / "summary.json").is_file())
        self.assertTrue(list((evidence / "trace2").glob("*.jsonl")))
        rendered = json.dumps(summary)
        self.assertNotIn(str(evidence), rendered)
        self.assertNotIn(str(SRC), rendered)
        fixture = evidence / "run" / "fixture"
        self.assertIn("This design requires", (fixture / "main.html").read_text())
        self.assertIn("125 kW", (fixture / "motor.html").read_text())
        self.assertEqual((fixture / "notes.txt").read_text(), "third worker\n")
        self.assertEqual(
            git(fixture, "rev-parse", "--short=12", "HEAD").stdout.strip(),
            summary["orchestrator"]["final_commit"],
        )


if __name__ == "__main__":
    unittest.main()
