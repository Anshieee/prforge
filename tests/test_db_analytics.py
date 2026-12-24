import datetime as dt
import tempfile
import unittest
from pathlib import Path

from prforge import analytics, config, db, pool


class DbTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "t.db"
        db.init(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_init_is_idempotent(self):
        db.init(self.path)
        with db.connect(self.path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("repos", "issues", "runs", "attempts", "prs", "events", "kv"):
            self.assertIn(t, tables)

    def test_kv_roundtrip(self):
        with db.connect(self.path) as conn:
            db.kv_set(conn, "a", 1)
            db.kv_set(conn, "a", 2)
            self.assertEqual(db.kv_get(conn, "a"), "2")
            self.assertEqual(db.kv_get(conn, "missing", "d"), "d")

    def test_analytics_counts(self):
        with db.connect(self.path) as conn:
            conn.execute("INSERT INTO repos (full_name, status, score) VALUES ('a/b','active',10)")
            conn.execute("INSERT INTO prs (repo, number, url, created_at, state, stuck_days)"
                         " VALUES ('a/b',1,'u', ?, 'open', 9)", (db.now(),))
            conn.execute("INSERT INTO attempts (repo, stage, outcome, at) VALUES ('a/b','tests','dropped', ?)",
                         (db.now(),))
            page, stats = analytics.render(conn)
        self.assertEqual(stats["open_now"], 1)
        self.assertEqual(stats["stuck_7"], 1)
        self.assertEqual(stats["pool_active"], 1)
        self.assertIn("prforge", page)
        self.assertIn("a/b", page)


class PoolMathTests(unittest.TestCase):
    def test_score_rewards_outside_merges_and_rate(self):
        hot = pool._score(outside=10, total=10, good_issues=5, has_ci=True, stars=500)
        cold = pool._score(outside=1, total=40, good_issues=0, has_ci=False, stars=500)
        self.assertGreater(hot, cold)

    def test_giant_repo_penalty(self):
        self.assertLess(pool._score(5, 10, 5, True, 200000), pool._score(5, 10, 5, True, 1000))

    def test_cooldown(self):
        self.assertTrue(pool.cooldown_ok({}))
        recent = (dt.datetime.now() - dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%S")
        self.assertFalse(pool.cooldown_ok({"last_used_at": recent}, cooldown_days=21))
        old = (dt.datetime.now() - dt.timedelta(days=40)).strftime("%Y-%m-%dT%H:%M:%S")
        self.assertTrue(pool.cooldown_ok({"last_used_at": old}, cooldown_days=21))


if __name__ == "__main__":
    unittest.main()
