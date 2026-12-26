import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from prforge import config, gitutil, verify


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


class MonorepoTests(unittest.TestCase):
    def test_root_project_is_used_when_config_is_at_top(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "pyproject.toml", "[project]\nname='x'\n")
            self.assertEqual(verify.project_root(d), d)

    def test_single_child_package_is_used(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "README.md", "x")
            _write(Path(d) / "packages" / "core" / "pyproject.toml", "[project]\nname='c'\n")
            self.assertEqual(verify.project_root(d), str(Path(d) / "packages" / "core"))

    def test_two_child_packages_are_ambiguous(self):
        with tempfile.TemporaryDirectory() as d:
            _write(Path(d) / "a" / "pyproject.toml", "x")
            _write(Path(d) / "b" / "pyproject.toml", "x")
            self.assertEqual(verify.project_root(d), d)


class VerifiableTests(unittest.TestCase):
    def _entries(self, names):
        return [{"name": n, "type": ("dir" if n in ("tests", "test", "src") else "file")} for n in names]

    def test_build_config_and_tests_is_verifiable(self):
        ok, why = verify.verifiable_from_listing(self._entries(["pyproject.toml", "tests", "README.md"]))
        self.assertTrue(ok)

    def test_no_build_config_is_not_verifiable(self):
        ok, why = verify.verifiable_from_listing(self._entries(["README.md", "packages", "tests"]))
        self.assertFalse(ok)
        self.assertEqual(why, "no_build_config_at_root")

    def test_no_tests_dir_is_not_verifiable(self):
        ok, why = verify.verifiable_from_listing(self._entries(["pyproject.toml", "src", "README.md"]))
        self.assertFalse(ok)
        self.assertEqual(why, "no_tests_dir_at_root")

class WorkdirEnvTests(unittest.TestCase):
    def test_tmp_and_pip_cache_live_inside_the_candidate_dir(self):
        with tempfile.TemporaryDirectory() as d:
            env = verify._env({"kind": "python"}, d)
            self.assertTrue(env["TMPDIR"].startswith(d), env["TMPDIR"])
            self.assertTrue(os.path.isdir(env["TMPDIR"]))
            self.assertEqual(env["PIP_CACHE_DIR"], env["TMPDIR"])
            self.assertEqual(env["TMP"], env["TMPDIR"])
            self.assertEqual(env["PIP_NO_CACHE_DIR"], "1")

    def test_no_workdir_still_runs(self):
        env = verify._env({"kind": "python"})
        self.assertEqual(env["CI"], "1")


class MemoryCapTests(unittest.TestCase):
    """A candidate's command may not take the machine's memory with it."""

    def test_a_command_that_eats_memory_is_stopped(self):
        with mock.patch.object(config, "MAX_TEST_MEMORY_BYTES", 256 * 1024 * 1024):
            code, out = verify._run(
                [sys.executable, "-c", "b = bytearray(2 * 1024 ** 3)"], None, dict(os.environ), 60)
        self.assertNotEqual(code, 0)
        self.assertIn("memory", out.lower())

    def test_a_normal_command_still_runs(self):
        code, out = verify._run([sys.executable, "-c", "print('ok')"], None, dict(os.environ), 60)
        self.assertEqual(code, 0)
        self.assertIn("ok", out)
