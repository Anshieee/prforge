import unittest

from prforge import pool


class BotTests(unittest.TestCase):
    """A PR from a bot is not evidence that a project welcomes outside humans."""

    def test_bot_prs_are_not_outside_contributions(self):
        items = [
            {"repository_url": "https://api.github.com/repos/a/b", "author_association": "NONE",
             "user": {"login": "dependabot[bot]", "type": "Bot"}},
            {"repository_url": "https://api.github.com/repos/a/b", "author_association": "NONE",
             "user": {"login": "renovate", "type": "User"}},
            {"repository_url": "https://api.github.com/repos/a/b", "author_association": "NONE",
             "user": {"login": "realperson", "type": "User"}},
        ]
        agg = pool._aggregate(items)
        self.assertEqual(agg["a/b"]["outside"], 1)
        self.assertEqual(agg["a/b"]["total"], 1)

    def test_owner_prs_are_not_outside(self):
        items = [{"repository_url": "https://api.github.com/repos/a/b", "author_association": "OWNER",
                  "user": {"login": "owner", "type": "User"}}]
        agg = pool._aggregate(items)
        self.assertEqual(agg["a/b"]["outside"], 0)
        self.assertEqual(agg["a/b"]["total"], 1)

    def test_member_prs_are_not_outside(self):
        items = [{"repository_url": "https://api.github.com/repos/a/b", "author_association": "MEMBER",
                  "user": {"login": "staff", "type": "User"}}]
        self.assertEqual(pool._aggregate(items)["a/b"]["outside"], 0)

    def test_bot_detection(self):
        self.assertTrue(pool.is_bot({"user": {"login": "github-actions[bot]", "type": "Bot"}}))
        self.assertTrue(pool.is_bot({"user": {"login": "some-bot", "type": "User"}}))
        self.assertFalse(pool.is_bot({"user": {"login": "robert", "type": "User"}}))


class HealthTests(unittest.TestCase):
    class FakeGH:
        def __init__(self, items):
            self.items = items
            self._sleep_calls = 0

        def search_issues(self, *a, **k):
            return self.items

        def _sleep(self, *a):
            self._sleep_calls += 1

    def test_verify_health_counts_only_humans(self):
        gh = self.FakeGH([
            {"author_association": "CONTRIBUTOR", "user": {"login": "human", "type": "User"}},
            {"author_association": "NONE", "user": {"login": "dep[bot]", "type": "Bot"}},
            {"author_association": "MEMBER", "user": {"login": "staff", "type": "User"}},
        ])
        counts = pool.verify_health(gh, "a/b", sleep=0)
        self.assertEqual(counts, {"outside": 1, "total": 2})


if __name__ == "__main__":
    unittest.main()
