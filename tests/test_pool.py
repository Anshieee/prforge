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
        self.assertEqual(counts["outside"], 1)
        self.assertEqual(counts["total"], 2)
        self.assertEqual(list(counts["authors"]), ["human"])


if __name__ == "__main__":
    unittest.main()


class DiversityTests(unittest.TestCase):
    def test_small_team_with_no_members_is_not_an_open_door(self):
        counts = {"outside": 98, "total": 100,
                  "authors": {"a": 45, "b": 33, "c": 16}, "first_timers": 0}
        self.assertFalse(pool.admits_newcomers(counts))

    def test_broad_contributor_base_is_an_open_door(self):
        counts = {"outside": 20, "total": 25,
                  "authors": {"a": 4, "b": 3, "c": 3, "d": 2, "e": 2, "f": 1}, "first_timers": 5}
        self.assertTrue(pool.admits_newcomers(counts))

    def test_few_authors_but_a_first_timer_is_an_open_door(self):
        counts = {"outside": 8, "total": 10, "authors": {"a": 3, "b": 3, "c": 2}, "first_timers": 2}
        self.assertTrue(pool.admits_newcomers(counts))

    def test_one_person_dominating_is_rejected(self):
        counts = {"outside": 10, "total": 12, "authors": {"a": 9, "b": 1, "c": 0}, "first_timers": 0}
        n, share, _ = pool.diversity(counts)
        self.assertEqual(n, 3)
        self.assertGreater(share, 0.6)
        self.assertFalse(pool.admits_newcomers(counts))
