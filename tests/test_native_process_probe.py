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


def has_subprocess_trace(path):
    sources = [path / "lspec.py"]
    package = path / "lspec_core"
    if package.is_dir():
        sources += sorted(package.rglob("*.py"))
    for source in sources:
        try:
            if "LSPEC_SUBPROCESS_TRACE" in source.read_text(
                encoding="utf-8", errors="replace"
            ):
                return True
        except OSError:
            continue
    return False


def find_src():
    candidates = []
    env = os.environ.get("LSPEC_SRC")
    if env:
        candidates.append(Path(env))
    candidates += [HERE.parent / "live-spec", HERE.parent.parent]
    for path in candidates:
        if (
            (path / "lspec.py").is_file()
            and (path / "live-spec.html").is_file()
            and has_subprocess_trace(path)
        ):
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

    def test_resume_start_is_required_and_nonzero_fails(self):
        self.assertIn("o-start-resume", npp.START_SPANS)
        records = [
            SimpleNamespace(name=name, rc=0)
            for name in npp.START_SPANS
            if name != "o-start-resume"
        ]
        self.assertFalse(npp.start_spans_ok(records))
        records.append(SimpleNamespace(name="o-start-resume", rc=0))
        self.assertTrue(npp.start_spans_ok(records))
        next(r for r in records if r.name == "o-start-resume").rc = 1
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
        local_limits = " ".join(summary["limitations"])
        self.assertIn("Windows measurement: none in this run", local_limits)
        self.assertNotIn("no new Windows measurement", local_limits.lower())

    def test_overall_pass_requires_resume_floor_carried(self):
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
            {"start_spans_clean": True, "resume_floor_carried": False},
        )
        self.assertFalse(summary["overall_pass"])


class ResumeStateTests(unittest.TestCase):
    def test_state_path_uses_dot_git_dir_or_worktree_gitdir_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            state_dir = repo / ".git" / "lspec"
            state_dir.mkdir(parents=True)
            handoff = {"head": "a" * 40, "floor": "b" * 40}
            state_path = state_dir / "handoff.json"
            state_path.write_text(json.dumps(handoff), encoding="utf-8")
            self.assertEqual(
                npp.repo_state_path(repo, "handoff.json"), state_path.resolve()
            )
            self.assertEqual(npp.read_repo_state(repo, "handoff.json"), handoff)

            wt = Path(tmp) / "wt"
            wt.mkdir()
            gitdir = Path(tmp) / "gitdirs" / "wt"
            (gitdir / "lspec").mkdir(parents=True)
            (wt / ".git").write_text("gitdir: %s\n" % gitdir, encoding="utf-8")
            self.assertEqual(
                npp.repo_state_path(wt, "request.json"),
                (gitdir / "lspec" / "request.json").resolve(),
            )
            relative = wt / "relative-gitdir"
            (relative / "lspec").mkdir(parents=True)
            (wt / ".git").write_text("gitdir: relative-gitdir\n", encoding="utf-8")
            self.assertEqual(
                npp.repo_state_path(wt, "request.json"),
                (relative / "lspec" / "request.json").resolve(),
            )

    def test_missing_or_malformed_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            (repo / ".git" / "lspec").mkdir(parents=True)
            with self.assertRaises(npp.ProbeError):
                npp.read_repo_state(repo, "handoff.json")
            (repo / ".git" / "lspec" / "request.json").write_text(
                "[]\n", encoding="utf-8"
            )
            with self.assertRaises(npp.ProbeError):
                npp.read_repo_state(repo, "request.json")
            with self.assertRaises(npp.ProbeError):
                npp.repo_state_path(Path(tmp) / "missing", "handoff.json")

    def test_resume_floor_carried_compares_handoff_floor_or_head(self):
        head = "a" * 40
        floor = "b" * 40
        self.assertTrue(
            npp.resume_floor_carried({"head": head, "floor": floor}, {"floor": floor})
        )
        self.assertFalse(
            npp.resume_floor_carried({"head": head, "floor": floor}, {"floor": head})
        )
        self.assertTrue(npp.resume_floor_carried({"head": head}, {"floor": head}))
        self.assertFalse(npp.resume_floor_carried({"head": head}, {}))
        self.assertFalse(npp.resume_floor_carried({}, {"floor": head}))
        self.assertFalse(npp.resume_floor_carried(None, {"floor": head}))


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

    def test_windows_limitation_tracks_the_actual_run(self):
        local = npp.windows_limitation("local-linux", "abc", "Linux")
        self.assertIn("Windows measurement: none in this run", local)
        self.assertIn("Linux only", local)
        self.assertNotIn("no new Windows measurement", local.lower())
        remote = npp.windows_limitation("windows-ssh", "84b1438", "Windows-11")
        self.assertIn("Windows measurement:", remote)
        self.assertIn("84b1438", remote)
        self.assertIn("Windows-11", remote)
        self.assertIn("copied back", remote)
        self.assertNotIn("no new Windows measurement", remote.lower())
        stale = (
            "Windows-over-SSH is implemented. A prior run was recorded; this "
            "revision makes no new Windows measurement."
        )
        self.assertTrue(npp.is_windows_limitation(stale))
        self.assertTrue(npp.is_windows_limitation(remote))
        self.assertFalse(npp.is_windows_limitation("ordinary limitation"))

    def test_successful_remote_run_copies_summary_trace_and_logs(self):
        args = ssh_args()
        args.no_upload = True
        args.timeout = 1
        payload = {
            "artifact_under_test": {
                "commit": "84b143808847931c2f282a34028d12bdf6ca7cd4"
            },
            "probe": {"platform": "Windows-11"},
            "limitations": [
                "Windows-over-SSH is implemented. A prior run was recorded; this "
                "revision makes no new Windows measurement."
            ],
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
            elif cmd[-1].endswith("subprocess-remote"):
                destination.mkdir(parents=True, exist_ok=True)
                span = destination / "000-w1-start"
                span.mkdir()
                (span / "lspec-subprocess-41-abc.jsonl").write_text(
                    '{"schema":"lspec-subprocess-trace-v1"}\n'
                )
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
            windows_lines = [
                line
                for line in summary["limitations"]
                if npp.is_windows_limitation(line)
            ]
            self.assertEqual(len(windows_lines), 1)
            self.assertIn("84b143808847931c2f282a34028d12bdf6ca7cd4", windows_lines[0])
            self.assertIn("Windows-11", windows_lines[0])
            self.assertNotIn("no new Windows measurement", windows_lines[0].lower())
            self.assertTrue((local / "summary.json").is_file())
            self.assertTrue((local / "trace2-remote" / "000-w1-start.jsonl").is_file())
            self.assertTrue(
                (
                    local
                    / "subprocess-remote"
                    / "000-w1-start"
                    / "lspec-subprocess-41-abc.jsonl"
                ).is_file()
            )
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
            if cmd[-1].endswith("subprocess-remote"):
                return subprocess.CompletedProcess(
                    cmd, 1, stdout="", stderr="subprocess trace not present\n"
                )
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


class SubprocessTraceTests(unittest.TestCase):
    def _record(self, **overrides):
        record = {
            "schema": npp.SUBPROCESS_SCHEMA,
            "time": "2026-12-14T10:00:00.000+00:00",
            "process": 41,
            "call_function": "git",
            "call_line": 728,
            "call_file": "lspec.py",
            "argv": ["git", "status"],
            "resolved": "/usr/bin/git",
            "kind": "git-binary",
            "cwd": "/work",
            "wall_seconds": 0.5,
            "returncode": 0,
            "error": None,
        }
        record.update(overrides)
        return record

    def test_parses_records_by_kind_and_call_site(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            records = [
                self._record(),
                self._record(
                    call_function="_pgit",
                    call_line=99,
                    resolved="C:/Git/cmd/git.exe",
                    kind="git-launcher",
                    wall_seconds=0.25,
                ),
            ]
            (directory / "lspec-subprocess-41-aa.jsonl").write_text(
                "\n".join(json.dumps(r) for r in records) + "\n",
                encoding="utf-8",
            )
            parsed = npp.parse_subprocess_dir(directory)
            sanitized = npp.sanitize_subprocess(parsed, [])
        self.assertEqual(parsed["files"], 1)
        self.assertEqual(parsed["processes"], 1)
        self.assertEqual(parsed["records"], 2)
        self.assertAlmostEqual(parsed["wall_s"], 0.75)
        self.assertEqual(parsed["by_kind"]["git-binary"]["records"], 1)
        self.assertEqual(parsed["by_kind"]["git-launcher"]["records"], 1)
        self.assertEqual(
            sorted(parsed["by_call_site"]), ["lspec.py:_pgit:99", "lspec.py:git:728"]
        )
        self.assertEqual(sanitized["launcher_records"], 1)
        self.assertEqual(sanitized["git_binary_records"], 1)
        self.assertTrue(npp.span_subprocess_complete("cli", parsed))

    def test_malformed_partial_and_schema_are_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            good = json.dumps(self._record())
            wrong_schema = json.dumps(self._record(schema="other"))
            missing_field = self._record()
            del missing_field["kind"]
            content = "\n".join(
                [
                    good,
                    "not-json",
                    wrong_schema,
                    json.dumps(missing_field),
                ]
            )
            # No trailing newline: the last complete-looking line is partial.
            (directory / "lspec-subprocess-41-bb.jsonl").write_text(
                content, encoding="utf-8"
            )
            parsed = npp.parse_subprocess_dir(directory)
        self.assertEqual(parsed["records"], 1)
        self.assertEqual(parsed["malformed"], 2)
        self.assertEqual(parsed["schema_mismatch"], 1)
        self.assertEqual(parsed["partial"], 1)
        self.assertFalse(npp.span_subprocess_complete("cli", parsed))

    def test_missing_directory_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            parsed = npp.parse_subprocess_dir(Path(tmp) / "nope")
        self.assertEqual(parsed["records"], 0)
        self.assertTrue(parsed["errors"])
        self.assertFalse(npp.span_subprocess_complete("cli", parsed))

    def test_summary_aggregates_and_sanitizes_subprocess_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "evidence"
            fixture = Path(tmp) / "fixture"
            evidence.mkdir()
            fixture.mkdir()
            span_dir = evidence / "subprocess" / "000-cli"
            span_dir.mkdir(parents=True)
            resolved = str(evidence / "bin" / "git")
            (span_dir / "lspec-subprocess-41-cc.jsonl").write_text(
                json.dumps(self._record(resolved=resolved, cwd=str(fixture))) + "\n",
                encoding="utf-8",
            )
            trace = evidence / "trace2" / "000-cli.jsonl"
            trace.parent.mkdir(parents=True)
            trace.write_text("", encoding="utf-8")
            record = SimpleNamespace(
                name="000-cli",
                kind="cli",
                role="w1",
                cwd=str(fixture),
                argv=[str(evidence / "lspec.py"), "start"],
                trace_file=str(trace),
                subprocess_dir=str(span_dir),
                sid="sid",
                rc=0,
                wall_s=0.1,
                stdout="",
                stderr="",
                phase="measure",
            )
            runner = SimpleNamespace(
                evidence=evidence, fixture=fixture, python="python", records=[record]
            )
            summary = npp.summarize(
                runner,
                {
                    "path": Path(tmp) / "src",
                    "commit": "0" * 40,
                    "lspec_py_sha256": "0" * 64,
                    "main_html_sha256": "0" * 64,
                    "has_announce": False,
                    "has_claim": False,
                    "has_board": False,
                    "has_subprocess_trace": True,
                },
                {"base_commit": "x", "seed_commit": "y", "branches": {}},
                {},
                {},
                {},
            )
        self.assertEqual(summary["totals"]["subprocess_records"], 1)
        self.assertEqual(summary["totals"]["subprocess_files"], 1)
        self.assertTrue(summary["totals"]["subprocess_complete"])
        self.assertTrue(summary["checks"]["subprocess_traces_complete"])
        rendered = json.dumps(summary)
        self.assertNotIn(str(evidence), rendered)
        self.assertNotIn(str(fixture), rendered)
        self.assertIn("<evidence>/bin/git", rendered)


class LadderNormalizationTests(unittest.TestCase):
    def test_normalize_sizes_accepts_text_and_lists(self):
        self.assertEqual(npp.normalize_sizes("1,2,4,8"), [1, 2, 4, 8])
        self.assertEqual(npp.normalize_sizes("8 2, 1"), [1, 2, 8])
        self.assertEqual(npp.normalize_sizes([4, 2]), [2, 4])

    def test_normalize_sizes_refuses_bad_input(self):
        for bad in ("", "0", "-1", "1,1", "1,x", "2.5"):
            with self.assertRaises(npp.ProbeError):
                npp.normalize_sizes(bad)

    def test_history_entry_ids_counts_only_merged_entries(self):
        text = (
            '<li id="hist-base"></li><li id="hist-1"></li>'
            '<li id="hist-2"></li><li id="other"></li>'
        )
        self.assertEqual(npp.history_entry_ids(text), [1, 2])
        self.assertEqual(npp.history_entry_ids('<li id="hist-base"></li>'), [])

    def test_require_history_size_refuses_negative_values(self):
        self.assertEqual(npp.require_history_size(0), 0)
        self.assertEqual(npp.require_history_size(8), 8)
        for bad in (-1, None, "1", True):
            with self.assertRaises(npp.ProbeError):
                npp.require_history_size(bad)


def history_merge(index=1, **overrides):
    merge = {
        "index": index,
        "side_commit": "a" * 12,
        "merge_commit": "b" * 12,
        "parents": 2,
        "receipt": True,
        "hooks": ["pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"],
        "files": ["history.html"],
        "entry": "hist-%d" % index,
        "subject": "docs: merge history %d" % index,
        "side_receipt": True,
        "side_hooks": [
            "pre-commit",
            "prepare-commit-msg",
            "commit-msg",
            "post-commit",
        ],
        "side_subject": "docs: history %d" % index,
    }
    merge.update(overrides)
    return merge


class HistoryManifestTests(unittest.TestCase):
    def test_valid_manifest_passes(self):
        self.assertEqual(
            npp.validate_history_manifest([history_merge(1), history_merge(2)], 2),
            [],
        )

    def test_wrong_count_parents_receipt_and_hooks_fail(self):
        cases = [
            ([history_merge(1)], 2),
            ([history_merge(1, parents=1)], 1),
            ([history_merge(1, receipt=False)], 1),
            ([history_merge(1, side_receipt=False)], 1),
            ([history_merge(1, hooks=["pre-commit"])], 1),
            ([history_merge(1, side_hooks=[])], 1),
            ([history_merge(1, files=["notes.txt"])], 1),
            ([history_merge(2)], 1),
        ]
        for merges, size in cases:
            self.assertTrue(npp.validate_history_manifest(merges, size))


class LadderSummaryTests(unittest.TestCase):
    def _summary(self, size, hashes=None, records=10, passed=True):
        return {
            "history": {"size": size, "count": size, "setup_s": 1.0},
            "totals": {
                "git_processes": 100,
                "git_children": 5,
                "hook_children": 4,
                "hook_wall_s": 0.5,
                "subprocess_records": records,
                "subprocess_processes": 2,
                "subprocess_wall_s": 0.25,
                "subprocess_by_kind": {"git-binary": {"records": records}},
                "subprocess_complete": True,
            },
            "final_content_sha256": hashes or {"main": "m", "motor": "o", "notes": "n"},
            "measured_wall_s": 2.0,
            "overall_pass": passed,
            "error": None,
        }

    def test_valid_ladder_passes(self):
        ladder = npp.ladder_summary({1: self._summary(1), 2: self._summary(2)}, [1, 2])
        self.assertTrue(ladder["overall_pass"])
        self.assertTrue(all(ladder["checks"].values()))
        self.assertEqual(ladder["sizes"]["2"]["history_merges"], 2)
        self.assertEqual(ladder["sizes"]["2"]["history_setup_s"], 1.0)
        self.assertEqual(ladder["sizes"]["2"]["subprocess_records"], 10)

    def test_wrong_history_size_fails(self):
        bad = self._summary(2)
        bad["history"]["count"] = 1
        ladder = npp.ladder_summary({1: self._summary(1), 2: bad}, [1, 2])
        self.assertFalse(ladder["checks"]["history_sizes_match"])
        self.assertFalse(ladder["overall_pass"])

    def test_different_final_contents_fail(self):
        other = self._summary(
            2, hashes={"main": "different", "motor": "o", "notes": "n"}
        )
        ladder = npp.ladder_summary({1: self._summary(1), 2: other}, [1, 2])
        self.assertFalse(ladder["checks"]["final_replay_equivalent"])
        self.assertFalse(ladder["overall_pass"])

    def test_missing_final_hashes_fail(self):
        missing = self._summary(1)
        missing["final_content_sha256"] = {}
        ladder = npp.ladder_summary({1: missing}, [1])
        self.assertFalse(ladder["checks"]["final_replay_equivalent"])
        self.assertFalse(ladder["overall_pass"])

    def test_missing_size_fails(self):
        ladder = npp.ladder_summary({1: self._summary(1)}, [1, 2])
        self.assertFalse(ladder["checks"]["requested_sizes_run"])
        self.assertFalse(ladder["overall_pass"])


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
        self.assertEqual(summary["probe"]["history_size"], 0)
        self.assertEqual(summary["history"]["count"], 0)
        self.assertTrue(summary["checks"]["history_entries"])
        self.assertTrue(summary["checks"]["subprocess_available"])
        self.assertTrue(summary["checks"]["subprocess_traces_complete"])
        self.assertGreater(summary["totals"]["subprocess_records"], 0)
        self.assertEqual(summary["totals"]["subprocess_complete"], True)
        self.assertTrue(
            list((evidence / "subprocess").glob("*/lspec-subprocess-*.jsonl"))
        )
        self.assertTrue(summary["checks"]["resume_floor_carried"])
        resume = [s for s in summary["spans"] if s["name"] == "o-start-resume"]
        self.assertEqual(len(resume), 1)
        resume_span = resume[0]
        self.assertEqual(resume_span["kind"], "cli")
        self.assertEqual(resume_span["rc"], 0)
        self.assertIn("--resume", resume_span["argv"])
        self.assertIn(summary["orchestrator"]["handoff_head"], resume_span["argv"])
        self.assertGreater(resume_span["git_processes"], 0)
        self.assertTrue(resume_span["subprocess"]["complete"])
        self.assertGreater(resume_span["subprocess"]["records"], 0)
        self.assertTrue((evidence / resume_span["trace2"]).is_file())
        self.assertEqual(
            summary["totals"]["git_processes"],
            sum(s["git_processes"] for s in summary["spans"]),
        )
        self.assertEqual(
            summary["totals"]["subprocess_records"],
            sum(s["subprocess"]["records"] for s in summary["spans"]),
        )
        self.assertGreaterEqual(summary["setup"]["totals"]["spans"], 2)
        setup_names = {span["name"] for span in summary["setup"]["spans"]}
        self.assertIn("fixture-check", setup_names)
        self.assertIn("trace2-available", setup_names)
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
        head = git(fixture, "rev-parse", "HEAD").stdout.strip()
        self.assertGreater(summary["orchestrator"]["resume_s"], 0)
        self.assertEqual(summary["orchestrator"]["handoff_head"], head)
        self.assertEqual(
            summary["orchestrator"]["resume_floor"],
            summary["orchestrator"]["handoff_floor"],
        )
        self.assertTrue(summary["orchestrator"]["resume_floor_carried"])

    def test_one_historical_merge_replay_is_gated_and_traced(self):
        evidence = Path(tempfile.mkdtemp(prefix="native-probe-history-test-"))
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
            history_size=1,
        )
        self.assertTrue(summary["overall_pass"], summary.get("error"))
        self.assertEqual(summary["probe"]["history_size"], 1)
        self.assertEqual(summary["history"]["count"], 1)
        self.assertEqual(summary["history"]["size"], 1)
        self.assertTrue(summary["history"]["valid"])
        self.assertTrue(summary["checks"]["history_valid"])
        self.assertTrue(summary["checks"]["history_entries"])
        self.assertTrue(summary["checks"]["subprocess_traces_complete"])
        self.assertGreater(summary["history"]["setup_s"], 0)
        self.assertGreater(len(summary["setup"]["spans"]), 0)
        self.assertGreater(summary["setup"]["totals"]["subprocess_records"], 0)
        self.assertGreater(summary["totals"]["subprocess_records"], 0)
        merge = summary["history"]["merges"][0]
        self.assertEqual(merge["parents"], 2)
        self.assertTrue(merge["receipt"])
        self.assertIn("pre-commit", merge["hooks"])
        self.assertIn("commit-msg", merge["hooks"])
        self.assertIn("history.html", merge["files"])
        self.assertTrue((evidence / "history-manifest.json").is_file())
        fixture = evidence / "run" / "fixture"
        history = (fixture / "history.html").read_text(encoding="utf-8")
        self.assertEqual(npp.history_entry_ids(history), [1])
        self.assertIn("This design requires", (fixture / "main.html").read_text())
        self.assertIn("125 kW", (fixture / "motor.html").read_text())
        self.assertEqual((fixture / "notes.txt").read_text(), "third worker\n")


if __name__ == "__main__":
    unittest.main()
