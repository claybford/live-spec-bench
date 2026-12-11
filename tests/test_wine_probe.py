"""Deterministic guards for the Wine Windows-path probe (wine-probe.sh).

These run without Wine or network: they assert the harness stays reproducible
and isolated, and, when a recorded run exists, that it passed every check. The
observable-behavior evidence itself is produced by ``./wine-probe.sh`` and
summarised in ``wine-probe.md`` / ``results/summary.json``.
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SCRIPT = HERE / "wine-probe.sh"
DOC = HERE / "wine-probe.md"

PY_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
GIT_SHA256 = "61c3b2828a05e801c8b0f70abfd6df3d8af8c25dfd117d96aadb28f6f326f391"
PY_URL = "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip"
GIT_URL = "https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/PortableGit-2.56.1.2-64-bit.7z.exe"

CHECKS = (
    "windows_python_runs_lspec",
    "platform_lock_branch_is_msvcrt",
    "portablegit_linked_worktree",
    "msvcrt_lock_serializes",
    "two_concurrent_announce",
    "six_concurrent_announce",
    "crlf_parity_real_collection",
    "autocrlf_and_gitattributes",
)


class ProbeHarness(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_script_is_executable(self):
        self.assertTrue(SCRIPT.exists(), "wine-probe.sh is missing")
        self.assertTrue(os.access(SCRIPT, os.X_OK), "wine-probe.sh is not executable")

    def test_script_is_syntactically_valid(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bash not available")
        subprocess.run([bash, "-n", str(SCRIPT)], check=True)

    def test_pins_official_urls_and_real_hashes(self):
        for needle in (PY_URL, GIT_URL, PY_SHA256, GIT_SHA256):
            self.assertIn(needle, self.text)

    def test_document_records_the_same_pins(self):
        doc = DOC.read_text(encoding="utf-8")
        for needle in (PY_SHA256, GIT_SHA256, PY_URL, GIT_URL):
            self.assertIn(needle, doc)

    def test_evidence_root_is_persistent_not_tmp(self):
        # A persistent default, and an explicit refusal of a temp evidence root.
        self.assertIn("lspec-bench-ev/wine-lspec", self.text)
        self.assertIn("/tmp/*", self.text)
        self.assertIn("must not be under /tmp", self.text)

    def test_uses_an_isolated_wine_prefix(self):
        self.assertIn('WINEPREFIX="${WINEPREFIX:-$EV_ROOT/wineprefix}"', self.text)
        self.assertIn("refusing to use the user's normal Wine prefix", self.text)
        self.assertIn("$HOME/.wine", self.text)

    def test_recorded_run_passed_every_check(self):
        root = Path(
            os.environ.get("LSPEC_WINE_EV", "/home/user/lspec-bench-ev/wine-lspec")
        )
        summary = root / "results" / "summary.json"
        if not summary.exists():
            self.skipTest("no recorded run at %s" % summary)
        data = json.loads(summary.read_text(encoding="utf-8"))
        self.assertTrue(data.get("overall_pass"), "recorded run did not pass overall")
        checks = data.get("checks", {})
        for name in CHECKS:
            self.assertIs(checks.get(name), True, "check failed or missing: %s" % name)
        # The reported artifact identity must be a commit + real hashes.
        art = data.get("artifact_under_test", {})
        self.assertRegex(art.get("commit", ""), r"^[0-9a-f]{40}$")
        for key in ("lspec_py_sha256", "live_spec_html_sha256"):
            self.assertRegex(art.get(key, ""), r"^[0-9a-f]{64}$")
        # The dependency gap is recorded, not hidden.
        self.assertIs(data.get("windows_python", {}).get("numpy_ok"), False)


if __name__ == "__main__":
    unittest.main()
