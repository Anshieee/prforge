import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prforge import config, db, digest


class QualitySplitTests(unittest.TestCase):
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

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _seed(self):
        with db.connect(self.db_path) as conn:
            cur = conn.execute("INSERT INTO runs (kind, started_at, target, status) VALUES ('daily',?,?,?)",
                               (db.now(), 10, "ok"))
            run = cur.lastrowid
            for i, state in enumerate(("merged", "closed", "open")):
                conn.execute("INSERT INTO prs (repo, number, url, branch, title, state, created_at,"
                             " last_checked_at, run_id) VALUES (?,?,?,?,?,?,?,?,?)",
                             (f"o/r{i}", i, f"https://github.com/o/r{i}/pull/{i}", "b", "t", state,
                              db.now(), db.now(), run))
            return run

    def test_the_wrong_rate_counts_only_settled_prs(self):
        run = self._seed()
        with db.connect(self.db_path) as conn:
            rows = db.quality_by_run(conn)
            totals = db.quality_totals(conn)
        self.assertEqual(rows[0]["run_id"], run)
        self.assertEqual((rows[0]["opened"], rows[0]["merged"], rows[0]["closed"], rows[0]["open"]),
                         (3, 1, 1, 1))
        self.assertEqual(rows[0]["wrong_rate"], 50.0)   # 1 of the 2 settled
        self.assertEqual(totals["wrong_rate"], 50.0)

    def test_an_unsettled_run_has_no_rate(self):
        with db.connect(self.db_path) as conn:
            conn.execute("INSERT INTO runs (kind, started_at, target, status) VALUES ('daily',?,?,?)",
                         (db.now(), 10, "empty"))
            rows = db.quality_by_run(conn)
        self.assertIsNone(rows[0]["wrong_rate"])

    def test_the_digest_carries_the_split(self):
        self._seed()
        with db.connect(self.db_path) as conn:
            text = digest.build(conn)
        self.assertIn("right vs wrong", text)
        self.assertIn("## right and wrong, per run", text)
        self.assertIn("50% wrong", text)

    def test_a_killed_run_is_not_left_running_for_days(self):
        from prforge import analytics
        with db.connect(self.db_path) as conn:
            conn.execute("INSERT INTO runs (kind, started_at, target, status) VALUES ('daily',?,?,?)",
                         ("2026-12-24T01:00:00+0000", 10, "running"))
            analytics.collect(conn)
            row = conn.execute("SELECT status FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(row["status"], "interrupted")

    def test_starting_a_run_marks_the_old_one_interrupted(self):
        from prforge import daily
        with db.connect(self.db_path) as conn:
            conn.execute("INSERT INTO runs (kind, started_at, target, status) VALUES ('daily',?,?,?)",
                         (db.now(), 10, "running"))
        daily.run_daily(target=5, gh=mock.Mock(search_issues=lambda *a, **k: []),
                        model=mock.Mock(available=lambda: (True, "dry_run")),
                        db_path=self.db_path, dry_run=True, log=lambda *a: None)
        with db.connect(self.db_path) as conn:
            rows = list(conn.execute("SELECT status FROM runs ORDER BY id"))
        self.assertEqual(rows[0]["status"], "interrupted")
        # the new run finished its (empty) pass, so it is not left running either
        self.assertNotEqual(rows[-1]["status"], "running")

    def test_the_page_carries_the_split(self):
        from prforge import analytics
        self._seed()
        with db.connect(self.db_path) as conn:
            page, stats = analytics.render(conn)
        self.assertIn("right and wrong, per run", page)
        self.assertEqual(stats["quality_total"]["wrong_rate"], 50.0)


if __name__ == "__main__":
    unittest.main()
