"""The operating config is rendered from its template, not stale.

No model, no paid session: template JSON, the render check, and a fake
sandbox delivery.  The installed OpenCode binary, when present, is only
asked for `debug config --standalone` with an isolated fake home.
"""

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
import config_check  # noqa: E402

FAKE_KEY = "test-not-a-real-key"
BWRAP = shutil.which("bwrap")
OPENCODE = shutil.which("opencode")


def render(name, key=FAKE_KEY):
    text = (HERE / name).read_text()
    assert "__FIREWORKS_API_KEY__" in text, name
    return json.loads(text.replace("__FIREWORKS_API_KEY__", key))


class Templates(unittest.TestCase):
    def test_both_templates_hide_websearch_and_deny_request_tools(self):
        for name in ("oc-oper.json.tmpl", "oc-inst.json.tmpl"):
            with self.subTest(name=name):
                cfg = render(name)
                self.assertIs(cfg.get("websearch"), False)
                permission = cfg["permission"]
                self.assertEqual(permission.get("websearch"), "deny")
                self.assertEqual(permission.get("webfetch"), "deny")
                self.assertEqual(permission.get("question"), "deny")

    def test_rendered_template_carries_a_fake_key(self):
        cfg = render("oc-oper.json.tmpl")
        self.assertEqual(cfg["provider"]["fireworks-ai"]["options"]["apiKey"], FAKE_KEY)


class RenderCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.template = self.tmp / "oc-oper.json.tmpl"
        self.rendered = self.tmp / "oc-oper.json"
        self.template.write_text((HERE / "oc-oper.json.tmpl").read_text())

    def write(self, config, path=None):
        path = path or self.rendered
        path.write_text(json.dumps(config, indent=1))
        return path

    def test_a_fresh_render_passes(self):
        config_check.check(self.write(render("oc-oper.json.tmpl")), self.template)

    def test_only_the_injected_key_may_differ(self):
        cfg = render("oc-oper.json.tmpl")
        cfg["provider"]["fireworks-ai"]["options"]["apiKey"] = "another-fake-key"
        config_check.check(self.write(cfg), self.template)

    def test_a_non_key_change_fails(self):
        cfg = render("oc-oper.json.tmpl")
        cfg["share"] = "enabled"
        with self.assertRaisesRegex(config_check.ConfigError, "differs from"):
            config_check.check(self.write(cfg), self.template)

    def test_a_missing_key_fails(self):
        cfg = render("oc-oper.json.tmpl")
        del cfg["provider"]["fireworks-ai"]["options"]["apiKey"]
        with self.assertRaisesRegex(config_check.ConfigError, "missing"):
            config_check.check(self.write(cfg), self.template)

    def test_an_unsubstituted_placeholder_fails(self):
        cfg = render("oc-oper.json.tmpl", "__FIREWORKS_API_KEY__")
        with self.assertRaisesRegex(config_check.ConfigError, "placeholder"):
            config_check.check(self.write(cfg), self.template)

    def test_the_cli_never_prints_the_key(self):
        cfg = render("oc-oper.json.tmpl")
        self.write(cfg)
        r = subprocess.run(
            [
                sys.executable,
                str(HERE / "config_check.py"),
                str(self.rendered),
                str(self.template),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(FAKE_KEY, r.stdout + r.stderr)

        cfg["share"] = "enabled"
        self.write(cfg)
        r = subprocess.run(
            [
                sys.executable,
                str(HERE / "config_check.py"),
                str(self.rendered),
                str(self.template),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 2)
        self.assertIn("differs from", r.stderr)
        self.assertNotIn(FAKE_KEY, r.stdout + r.stderr)


@unittest.skipUnless(BWRAP, "bwrap is not installed")
class SandboxConfig(unittest.TestCase):
    """The sandbox checks the selected rendered config before it execs a session."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.harness = self.tmp / "harness"
        self.harness.mkdir()
        shutil.copy2(HERE / "sandbox.sh", self.harness / "sandbox.sh")
        shutil.copy2(HERE / "config_check.py", self.harness / "config_check.py")
        for name in ("oc-oper.json.tmpl", "oc-inst.json.tmpl"):
            shutil.copy2(HERE / name, self.harness / name)
        self.write_configs()

        self.ev = self.tmp / "ev"
        self.home = self.tmp / "home"
        (self.home / ".config" / "opencode").mkdir(parents=True)
        (self.home / ".local" / "share" / "opencode").mkdir(parents=True)
        self.src = self.tmp / "src"
        self.src.mkdir()
        (self.src / "README").write_text("basis\n")
        for args in (("init", "-q"), ("add", "-A")):
            self.git(*args)
        self.git(
            "-c",
            "user.email=bench@local",
            "-c",
            "user.name=bench",
            "commit",
            "-qm",
            "basis",
        )
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        (self.repo / "README").write_text("cell\n")

    def git(self, *args):
        subprocess.run(
            ["git", "-C", str(self.src), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    def write_configs(self):
        for name in ("oc-oper.json", "oc-inst.json"):
            (self.harness / name).write_text(json.dumps(render(name + ".tmpl")))

    def run_sandbox(self):
        env = {
            **os.environ,
            "BENCH_EV": str(self.ev),
            "SANDBOX_HOME": str(self.home),
            "LSPEC_SRC": str(self.src),
        }
        return subprocess.run(
            [
                "bash",
                str(self.harness / "sandbox.sh"),
                str(self.repo),
                "--",
                "sh",
                "-c",
                'printf %s "$OPENCODE_CONFIG_CONTENT"',
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    def test_the_sandbox_delivers_the_rendered_config(self):
        r = self.run_sandbox()
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads(r.stdout)
        self.assertIs(cfg.get("websearch"), False)
        permission = cfg["permission"]
        self.assertEqual(permission.get("websearch"), "deny")
        self.assertEqual(permission.get("webfetch"), "deny")
        self.assertEqual(permission.get("question"), "deny")

    def test_the_sandbox_refuses_a_stale_rendered_config(self):
        cfg = render("oc-oper.json.tmpl")
        cfg["share"] = "enabled"
        (self.harness / "oc-oper.json").write_text(json.dumps(cfg))
        r = self.run_sandbox()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("differs from", r.stderr)
        self.assertNotIn(FAKE_KEY, r.stdout + r.stderr)


@unittest.skipUnless(OPENCODE, "opencode is not installed")
class InstalledOpenCode(unittest.TestCase):
    """The installed parser resolves the rendered denials; no run, no provider call."""

    def test_debug_config_resolves_the_rendered_denials(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        for name in (
            ".config/opencode",
            ".local/share/opencode",
            ".local/state/opencode",
            ".cache/opencode",
        ):
            (home / name).mkdir(parents=True)
        env = {
            **os.environ,
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_STATE_HOME": str(home / ".local/state"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "OPENCODE_CONFIG_CONTENT": json.dumps(render("oc-oper.json.tmpl")),
        }
        r = subprocess.run(
            [OPENCODE, "debug", "config", "--standalone"],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        documents = json.loads(r.stdout)
        info = next(d["info"] for d in documents if d["type"] == "document")
        permissions = {
            (p["action"], p["resource"], p["effect"]) for p in info["permissions"]
        }
        self.assertIs(info.get("websearch"), False)
        for action in ("websearch", "webfetch", "question"):
            self.assertIn((action, "*", "deny"), permissions)


if __name__ == "__main__":
    unittest.main()
