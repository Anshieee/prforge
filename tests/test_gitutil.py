import os
import subprocess
import tempfile
import unittest

from prforge import gitutil


def _repo(root):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
    with open(os.path.join(root, "README.md"), "w") as fh:
        fh.write("line one\nline two\nline three\n")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, env=env)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True, env=env)


class ApplyPatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        _repo(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_clean_patch_applies(self):
        patch = ("diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
                 "@@ -1,2 +1,2 @@\n line one\n-line two\n+line 2\n")
        ok, err = gitutil.apply_patch(self.root, patch)
        self.assertTrue(ok, err)
        with open(os.path.join(self.root, "README.md")) as fh:
            self.assertIn("line 2", fh.read())

    def test_wrong_hunk_count_still_applies(self):
        # the model wrote @@ -1,9 +1,9 @@ but the body has two lines: --recount fixes it
        patch = ("diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
                 "@@ -1,9 +1,9 @@\n line one\n-line two\n+line 2\n")
        ok, err = gitutil.apply_patch(self.root, patch)
        self.assertTrue(ok, err)
        with open(os.path.join(self.root, "README.md")) as fh:
            self.assertIn("line 2", fh.read())

    def test_patch_against_other_content_is_refused(self):
        patch = ("diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
                 "@@ -1,1 +1,1 @@\n-nothing like this\n+something\n")
        ok, _ = gitutil.apply_patch(self.root, patch)
        self.assertFalse(ok)

    def test_reset_tree_undoes_a_trial_patch(self):
        patch = ("diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
                 "@@ -1,2 +1,2 @@\n line one\n-line two\n+line 2\n")
        self.assertTrue(gitutil.apply_patch(self.root, patch)[0])
        gitutil.reset_tree(self.root)
        with open(os.path.join(self.root, "README.md")) as fh:
            self.assertIn("line two", fh.read())
