import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prforge import config, db, monitor


class FakeGH:
    login = "tester"

    def __init__(self, checks_state, runs=None):
        self.checks_state = checks_state
        self.runs = runs or []

    def pull(self, full_name, number):
        return {"state": "open", "head": {"sha": "abc"}, "merged": False,
                "created_at": db.now(), "mergeable_state": "unstable"}

    def checks(self, full_name, sha):
        return {"state": self.checks_state, "runs": self.runs}

    def reviews(self, full_name, number):
        return []

    def review_comments(self, full_name, number):
        return []

    def issue_comments(self, full_name, number):
        return []

    def delete_branch(self, *a, **k):
        return True


class FakeModel:
    def __init__(self):
        self.calls = 0

    def chat(self, *a, **k):
        self.calls += 1
        return "```diff\n```\nIMPOSSIBLE: nope"


class MonitorTriggerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.db_path = root / "t.db"
        db.init(self.db_path)
        self.patches = [mock.patch.object(config, "DATA", root),
                        mock.patch.object(config, "WORK", root / "work"),
                        mock.patch.object(config, "SITE", root / "site"),
                        mock.patch.object(config, "LOGS", root / "logs")]
        for p in self.patches:
            p.start()
        config.ensure_dirs()
        with db.connect(self.db_path) as conn:
            conn.execute("INSERT INTO prs (repo, number, url, branch, title, state, created_at,"
                         " last_checked_at) VALUES (?,?,?,?,?,'open',?,?)",
                         ("o/r", 1, "https://github.com/o/r/pull/1", "prforge/x", "t", db.now(), db.now()))

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_pending_ci_does_not_trigger_a_fix(self):
        model = FakeModel()
        monitor.run_monitor(log=lambda *a: None, gh=FakeGH("pending"), model=model,
                            db_path=self.db_path)
        self.assertEqual(model.calls, 0)

    def test_a_failed_check_triggers_a_fix_attempt(self):
        model = FakeModel()
        runs = [{"name": "tests", "conclusion": "failure", "status": "completed"}]
        with mock.patch.object(monitor, "auto_fix", return_value=(False, "nope")) as fix:
            monitor.run_monitor(log=lambda *a: None, gh=FakeGH("failure", runs),
                                model=model, db_path=self.db_path)
        self.assertEqual(fix.call_count, 1)

    def test_a_pending_check_never_reaches_the_fixer(self):
        with mock.patch.object(monitor, "auto_fix", return_value=(False, "nope")) as fix:
            monitor.run_monitor(log=lambda *a: None, gh=FakeGH("pending"), model=FakeModel(),
                                db_path=self.db_path)
        self.assertEqual(fix.call_count, 0)


if __name__ == "__main__":
    unittest.main()
