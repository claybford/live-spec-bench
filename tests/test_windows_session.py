"""The Windows session runner clears read-only git objects before removal.

No model and no paid session: opencode's snapshot store writes git object
files read-only, which shutil.rmtree refuses to unlink on Windows.  The guest
runner's force_rmtree is exercised here on the same shape; on Linux the plain
unlink path would already succeed, so this holds the helper wiring rather than
reproducing the Windows-only failure.
"""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import windows_session  # noqa: E402


class ForceRmtree(unittest.TestCase):
    def test_removes_a_tree_holding_a_read_only_object(self):
        with tempfile.TemporaryDirectory() as root:
            tree = Path(root) / "home"
            store = tree / ".local" / "share" / "opencode" / "snapshot"
            store.mkdir(parents=True)
            obj = store / "object"
            obj.write_text("git object", encoding="utf-8")
            os.chmod(obj, stat.S_IREAD)
            os.chmod(store, stat.S_IREAD | stat.S_IEXEC)
            windows_session.force_rmtree(tree)
            self.assertFalse(tree.exists())


if __name__ == "__main__":
    unittest.main()
