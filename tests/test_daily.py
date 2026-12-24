import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prforge import config, daily, db


class FakeModel:
    def __init__(self, ok=False, reason="HTTP 403: subscription ended"):
        self.ok = ok
        self.reason = reason
        self.calls = 0

    def available(self):
        return self.ok, self.reason

    def chat(self, *a, **k):
        self.calls += 1
        return "```diff\n```\nIMPOSSIBLE: nope"


class FakeGH:
    login = "tester"

    def search_issues(self, *a, **k):
        return []


class DailyLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db_path = root / "t.db"
        db.init(self.db_path)
        self.patches = [
            mock.patch.object(config, "DATA", root),
            mock.patch.object(config, "WORK", root / "work"),
            mock.patch.object(config, "SITE", root / "site"),
            mock.patch.object(config, "LOGS", root / "logs"),
        ]
        for p in self.patches:
            p.start()
        config.ensure_dirs()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_blocked_run_opens_nothing_and_says_why(self):
        result = daily.run_daily(target=50, gh=FakeGH(), model=FakeModel(ok=False),
                                 db_path=self.db_path, log=lambda *a: None)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["opened"], 0)
        self.assertIn("subscription ended", result["reason"])
        with db.connect(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM prs").fetchone()[0], 0)
            row = conn.execute("SELECT status, note FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["status"], "blocked")
        self.assertIn("model unavailable", row["note"])

    def test_stale_workdirs_are_cleared_at_start(self):
        stale = Path(config.WORK) / "candidates" / "old-run" / "repo"
        stale.mkdir(parents=True)
        (stale / "junk.bin").write_bytes(b"x" * 1024)
        daily.run_daily(target=1, gh=FakeGH(), model=FakeModel(ok=False),
                        db_path=self.db_path, log=lambda *a: None)
        self.assertFalse(stale.exists())

    def test_no_repos_means_empty_run_not_a_fake_pr(self):
        result = daily.run_daily(target=5, gh=FakeGH(), model=FakeModel(ok=True),
                                 db_path=self.db_path, log=lambda *a: None)
        self.assertEqual(result["opened"], 0)
        self.assertEqual(result["status"], "empty")

    def test_workdir_is_per_run_and_repo(self):
        a = daily._workdir(1, "owner/repo")
        b = daily._workdir(2, "owner/repo")
        self.assertNotEqual(a, b)
        self.assertIn("owner__repo", a)
        self.assertTrue(a.startswith(str(config.WORK)))


if __name__ == "__main__":
    unittest.main()
