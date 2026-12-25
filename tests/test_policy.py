import unittest

from prforge import policy


class PolicyTests(unittest.TestCase):
    def test_clean_repo_is_ok(self):
        p = policy.analyze({"CONTRIBUTING.md": "Fork the repo, open a pull request, run the tests."})
        self.assertEqual(p.ai, "ok")
        self.assertFalse(p.needs_permission)
        self.assertFalse(p.disclosure_required)

    def test_ai_ban_detected(self):
        text = ("## AI policy\n"
                "We do not accept AI-generated pull requests. Contributions that look "
                "machine generated will be closed without review.\n")
        p = policy.analyze({"CONTRIBUTING.md": text})
        self.assertEqual(p.ai, "ban")

    def test_ai_ban_without_contrib_word_is_ignored(self):
        # the project's own AI feature is not a contribution rule
        text = "This library provides AI-generated image captions for your photos."
        p = policy.analyze({"README.md": text})
        self.assertEqual(p.ai, "ok")

    def test_disclosure_requirement_is_ok_but_flagged(self):
        text = ("If you use an AI tool to write a pull request, please disclose that in the "
                "description so reviewers know.\n")
        p = policy.analyze({"CONTRIBUTING.md": text})
        self.assertEqual(p.ai, "ok")
        self.assertTrue(p.disclosure_required)

    def test_unclear_ai_rule_fails_closed(self):
        text = "We have thoughts about AI-assisted pull requests. Pull requests are welcome."
        p = policy.analyze({"CONTRIBUTING.md": text})
        self.assertEqual(p.ai, "unknown")

    def test_claim_rule_blocks_repo(self):
        text = "Please comment on the issue to be assigned before opening a pull request."
        p = policy.analyze({"CONTRIBUTING.md": text})
        self.assertTrue(p.needs_permission)

    def test_no_claim_rule_is_fine(self):
        p = policy.analyze({"CONTRIBUTING.md": "Open a pull request whenever you like. CI runs on every PR."})
        self.assertFalse(p.needs_permission)

    def test_missing_files_still_decide(self):
        p = policy.analyze({})
        self.assertEqual(p.ai, "ok")

    def test_ban_wins_over_disclosure(self):
        text = ("Do not use AI. AI-generated pull requests will be closed. "
                "If you must mention a tool, disclose it.\n")
        p = policy.analyze({"CONTRIBUTING.md": text})
        self.assertEqual(p.ai, "ban")


if __name__ == "__main__":
    unittest.main()


class RuleFileScopeTests(unittest.TestCase):
    """README prose about the project's own AI is not a contribution rule."""

    def test_readme_ai_prose_does_not_block(self):
        text = ("Our app uses AI to summarise pull requests and issues you follow. "
                "Built with a large language model.\n")
        p = policy.analyze({"README.md": text})
        self.assertEqual(p.ai, "ok")

    def test_unclear_rule_in_contributing_still_blocks(self):
        text = "We have a policy about AI-assisted pull requests. Contributions are welcome.\n"
        p = policy.analyze({"CONTRIBUTING.md": text})
        self.assertEqual(p.ai, "unknown")

    def test_ban_in_readme_still_counts(self):
        text = "AI-generated pull requests will be closed. Do not submit them.\n"
        p = policy.analyze({"README.md": text})
        self.assertEqual(p.ai, "ban")
