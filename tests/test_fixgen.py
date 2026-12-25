import json
import unittest

from prforge import fixgen

GOOD = """```diff
diff --git a/pkg/mod.py b/pkg/mod.py
--- a/pkg/mod.py
+++ b/pkg/mod.py
@@ -1,3 +1,3 @@
 def f():
-    return 1
+    return 2
```"""


class FixgenTests(unittest.TestCase):
    def test_parse_diff(self):
        patch, err = fixgen.parse_diff(GOOD)
        self.assertIsNone(err)
        self.assertIn("diff --git", patch)

    def test_impossible_reply(self):
        patch, err = fixgen.parse_diff("```diff\n```\nIMPOSSIBLE: needs a database schema change")
        self.assertIsNone(patch)
        self.assertIn("model_declined", err)

    def test_no_diff(self):
        patch, err = fixgen.parse_diff("I would change the file.")
        self.assertIsNone(patch)
        self.assertEqual(err, "no_diff_in_reply")

    def test_check_diff_accepts_small_fix(self):
        ok, info = fixgen.check_diff(GOOD.split("```diff\n")[1].split("```")[0])
        self.assertTrue(ok, info)

    def test_workflow_change_rejected(self):
        patch = ("diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n"
                 "--- a/.github/workflows/ci.yml\n+++ b/.github/workflows/ci.yml\n"
                 "@@ -1 +1,2 @@\n on: push\n+  bad: true\n")
        ok, reason = fixgen.check_diff(patch)
        self.assertFalse(ok)
        self.assertIn("forbidden_path", reason)

    def test_lockfile_rejected(self):
        patch = ("diff --git a/package-lock.json b/package-lock.json\n"
                 "--- a/package-lock.json\n+++ b/package-lock.json\n@@ -1 +1 @@\n{}\n+{}\n")
        ok, reason = fixgen.check_diff(patch)
        self.assertFalse(ok)
        self.assertIn("forbidden_path", reason)

    def test_huge_diff_rejected(self):
        body = "".join(f"+line{i}\n" for i in range(500))
        patch = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -0,0 +1,500 @@\n" + body)
        ok, reason = fixgen.check_diff(patch)
        self.assertFalse(ok)
        self.assertIn("diff_too_big", reason)

    def test_deletion_only_rejected(self):
        patch = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1 @@\n"
                 "-x = 1\n y = 2\n")
        ok, reason = fixgen.check_diff(patch)
        self.assertFalse(ok)
        self.assertEqual(reason, "no_additions")

    def test_report_reads_the_diff_summary(self):
        ok, info = fixgen.check_diff(GOOD.split("```diff\n")[1].split("```")[0])
        self.assertTrue(ok)
        rep = fixgen.report(info)
        self.assertIsInstance(rep, dict)
        self.assertIn("files", rep)
        self.assertEqual(fixgen.report({"files": ["a"]}), {"files": ["a"]})
        self.assertEqual(fixgen.report("not json"), {})

    def test_deletion_only_allowed_for_docs_lane(self):
        # a dead link or a flag that no longer exists is fixed by deleting it
        patch = ("diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
                 "@@ -1,2 +1 @@\n-See https://dead.test/page for details.\n Thanks.\n")
        ok, info = fixgen.check_diff(patch, allow_deletions=True)
        self.assertTrue(ok, info)
        self.assertEqual(json.loads(info)["files"], ["README.md"])
        self.assertEqual(json.loads(info)["added"], 0)

    def test_empty_diff_is_still_rejected_for_docs_lane(self):
        patch = "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n same\n"
        ok, reason = fixgen.check_diff(patch, allow_deletions=True)
        self.assertFalse(ok)
        self.assertEqual(reason, "no_additions")


class BareHunkTests(unittest.TestCase):
    """Models often emit a ---/+++ hunk without the diff --git header."""

    def test_bare_hunk_is_accepted_and_normalized(self):
        reply = "```diff\n--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-old\n+new\n```"
        patch, err = fixgen.parse_diff(reply)
        self.assertIsNone(err)
        self.assertTrue(patch.startswith("diff --git a/README.md b/README.md"))

    def test_reply_with_no_hunk_still_fails(self):
        patch, err = fixgen.parse_diff("```diff\njust some text\n```")
        self.assertIsNone(patch)
        self.assertEqual(err, "diff_missing_header")
