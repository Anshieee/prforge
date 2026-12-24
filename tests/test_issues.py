import unittest

from prforge import issues


class IssueFilterTests(unittest.TestCase):
    def test_pr_is_rejected(self):
        ok, reason = issues.prefilter({"pull_request": {"url": "x"}, "body": "x" * 200})
        self.assertFalse(ok)
        self.assertEqual(reason, "is_pr")

    def test_assigned_is_rejected(self):
        ok, reason = issues.prefilter({"body": "x" * 200, "assignees": [{"login": "a"}]})
        self.assertFalse(ok)
        self.assertEqual(reason, "assigned")

    def test_short_body_is_rejected(self):
        ok, reason = issues.prefilter({"body": "broken"})
        self.assertFalse(ok)
        self.assertEqual(reason, "body_too_short")

    def test_design_label_is_rejected(self):
        ok, reason = issues.prefilter({"body": "x" * 200, "labels": [{"name": "rfc"}]})
        self.assertFalse(ok)
        self.assertIn("label", reason)

    def test_good_first_issue_passes(self):
        ok, reason = issues.prefilter({"body": "x" * 200, "labels": [{"name": "good first issue"}]})
        self.assertTrue(ok)

    def test_label_score_prefers_good_first_issue(self):
        self.assertGreater(issues.label_score(["good first issue"]), issues.label_score(["bug"]))
        self.assertLess(issues.label_score(["discussion"]), 0)


class FakeGH:
    def __init__(self, timeline=None, comments=None, repo_issues=None):
        self.timeline = timeline or []
        self.comments = comments or []
        self.repo_issues = repo_issues or []

    def issue_timeline(self, full_name, number):
        return self.timeline

    def issue_comments(self, full_name, number):
        return self.comments

    def issues(self, full_name, labels=None, max_pages=1):
        return self.repo_issues


class PickTests(unittest.TestCase):
    def test_linked_pr_blocks_issue(self):
        gh = FakeGH(timeline=[{"event": "cross-referenced", "source": {"issue": {"pull_request": {"url": "x"}}}}],
                    repo_issues=[{"number": 1, "title": "fix it", "body": "x" * 200,
                                  "labels": [{"name": "good first issue"}]}])
        self.assertIsNone(issues.pick(gh, "o/r"))

    def test_claim_comment_blocks_issue(self):
        gh = FakeGH(comments=[{"body": "I'm working on this, will open a PR today"}],
                    repo_issues=[{"number": 2, "title": "fix it", "body": "x" * 200,
                                  "labels": [{"name": "bug"}]}])
        self.assertIsNone(issues.pick(gh, "o/r"))

    def test_free_issue_is_picked(self):
        gh = FakeGH(comments=[{"body": "same here, thanks for the report"}],
                    repo_issues=[{"number": 3, "title": "fix it", "body": "x" * 200,
                                  "labels": [{"name": "good first issue"}]}])
        got = issues.pick(gh, "o/r")
        self.assertIsNotNone(got)
        self.assertEqual(got["number"], 3)


if __name__ == "__main__":
    unittest.main()


class LabelAndingTests(unittest.TestCase):
    """The REST issues API ANDs labels; prforge must not depend on that."""

    def test_issue_with_one_wanted_label_is_kept(self):
        gh = FakeGH(repo_issues=[
            {"number": 5, "title": "docs wrong", "body": "x" * 200, "labels": [{"name": "documentation"}]},
            {"number": 6, "title": "chat", "body": "x" * 200, "labels": [{"name": "question"}]},
        ])
        got = issues.candidates(gh, "o/r")
        self.assertEqual([g["number"] for g in got], [5])

    def test_issue_with_no_wanted_label_is_skipped(self):
        gh = FakeGH(repo_issues=[
            {"number": 7, "title": "hi", "body": "x" * 200, "labels": [{"name": "question"}]},
        ])
        self.assertEqual(issues.candidates(gh, "o/r"), [])
