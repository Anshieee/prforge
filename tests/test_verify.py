import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from prforge import gitutil, verify


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class DetectTests(unittest.TestCase):
    def test_python_project_detected(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "tests" / "test_a.py", "def test_ok():\n    assert True\n")
            spec = verify.detect(d)
            self.assertIsNotNone(spec)
            self.assertEqual(spec["kind"], "python")

    def test_node_project_detected(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "package.json", '{"scripts": {"test": "node -e \\"process.exit(0)\\""}}')
            spec = verify.detect(d)
            # node must actually be installed for this to be usable
            if spec is None:
                self.skipTest("node not available on this host")
            self.assertEqual(spec["kind"], "node")

    def test_unknown_project_returns_none(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md", "hello")
            self.assertIsNone(verify.detect(d))


class VerifyTests(unittest.TestCase):
    def test_green_baseline_passes(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "tests" / "test_a.py", "def test_ok():\n    assert True\n")
            spec = verify.detect(d)
            result = verify.verify(d, spec)
            self.assertTrue(result["ok"], result)

    def test_red_baseline_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "tests" / "test_a.py", "def test_bad():\n    assert False\n")
            spec = verify.detect(d)
            result = verify.verify(d, spec)
            self.assertFalse(result["ok"])
            self.assertIn("baseline_tests_failed", result["reason"])


class PatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        _write(self.root / "mod.py", "def f():\n    return 1\n")
        subprocess.run(["git", "add", "-A"], cwd=self.root, check=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                       cwd=self.root, check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_apply_and_diff(self):
        patch = ("diff --git a/mod.py b/mod.py\n--- a/mod.py\n+++ b/mod.py\n"
                 "@@ -1,2 +1,2 @@\n def f():\n-    return 1\n+    return 2\n")
        ok, err = gitutil.apply_patch(str(self.root), patch)
        self.assertTrue(ok, err)
        self.assertIn("return 2", (self.root / "mod.py").read_text())

    def test_bad_patch_rejected(self):
        ok, err = gitutil.apply_patch(str(self.root), "diff --git a/nope.py b/nope.py\n--- a/nope.py\n+++ b/nope.py\n@@ -1 +1 @@\n-a\n+b\n")
        self.assertFalse(ok)

    def test_force_push_refused(self):
        with self.assertRaises(gitutil.GitError):
            gitutil.push(str(self.root), "https://example.invalid/x.git", "b", force=True)


if __name__ == "__main__":
    unittest.main()
