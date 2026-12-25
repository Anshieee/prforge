"""SQLite storage. One database, plain SQL, no ORM."""
import sqlite3
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
  full_name TEXT PRIMARY KEY,
  language TEXT,
  stars INTEGER DEFAULT 0,
  size_kb INTEGER DEFAULT 0,
  archived INTEGER DEFAULT 0,
  default_branch TEXT DEFAULT 'main',
  outside_merged INTEGER DEFAULT 0,
  total_merged INTEGER DEFAULT 0,
  outside_rate REAL DEFAULT 0,
  outside_authors INTEGER DEFAULT 0,
  top_author_share REAL DEFAULT 0,
  first_timers INTEGER DEFAULT 0,
  open_good_issues INTEGER DEFAULT 0,
  lane TEXT DEFAULT 'code',
  docs_ok INTEGER DEFAULT 0,
  ai_policy TEXT DEFAULT 'unknown',      -- ok | ban | unknown
  needs_permission INTEGER DEFAULT 0,    -- rules require claiming/approval first
  has_ci INTEGER DEFAULT 0,
  score REAL DEFAULT 0,
  status TEXT DEFAULT 'active',          -- active | paused | dropped
  drop_reason TEXT,
  added_at TEXT,
  checked_at TEXT,
  last_used_at TEXT,
  prs_opened INTEGER DEFAULT 0,
  prs_merged INTEGER DEFAULT 0,
  prs_closed INTEGER DEFAULT 0,
  prs_stuck INTEGER DEFAULT 0,
  test_failures INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS issues (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  repo TEXT NOT NULL,
  number INTEGER NOT NULL,
  title TEXT,
  url TEXT,
  labels TEXT,
  author TEXT,
  created_at TEXT,
  updated_at TEXT,
  body_chars INTEGER DEFAULT 0,
  assigned INTEGER DEFAULT 0,
  has_linked_pr INTEGER DEFAULT 0,
  claimed INTEGER DEFAULT 0,
  picked_at TEXT,
  verdict TEXT,                          -- open | used | rejected
  reason TEXT,
  UNIQUE(repo, number)
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT,
  started_at TEXT,
  finished_at TEXT,
  target INTEGER,
  opened INTEGER DEFAULT 0,
  dropped INTEGER DEFAULT 0,
  status TEXT,                           -- running | ok | blocked | failed
  note TEXT
);
CREATE TABLE IF NOT EXISTS attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER,
  repo TEXT,
  issue_number INTEGER,
  stage TEXT,                            -- policy|issue|model|patch|tests|publish|opened
  outcome TEXT,                          -- opened | dropped | error
  reason TEXT,
  model TEXT,
  branch TEXT,
  pr_number INTEGER,
  pr_url TEXT,
  test_summary TEXT,
  duration_s REAL,
  at TEXT
);
CREATE TABLE IF NOT EXISTS prs (
  repo TEXT,
  number INTEGER,
  url TEXT,
  issue_number INTEGER,
  branch TEXT,
  title TEXT,
  state TEXT DEFAULT 'open',             -- open | merged | closed
  created_at TEXT,
  merged_at TEXT,
  closed_at TEXT,
  review_state TEXT,
  needs_change INTEGER DEFAULT 0,
  ci_state TEXT,
  green INTEGER DEFAULT 1,
  fix_rounds INTEGER DEFAULT 0,
  last_checked_at TEXT,
  stuck_days REAL DEFAULT 0,
  close_reason TEXT,
  PRIMARY KEY (repo, number)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT,
  kind TEXT,
  repo TEXT,
  detail TEXT
);
CREATE TABLE IF NOT EXISTS kv (
  k TEXT PRIMARY KEY,
  v TEXT
);
"""


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


@contextmanager
def connect(path=None):
    # isolation_level=None: autocommit, so a long run never holds a write lock
    # that starves the pool refresh or the analytics pass
    conn = sqlite3.connect(str(path or config.DB_PATH), timeout=60, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=60000")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


MIGRATIONS = {
    "prs": {
        "run_id": "INTEGER",
    },
    "repos": {
        "test_failures": "INTEGER DEFAULT 0",
        "size_kb": "INTEGER DEFAULT 0",
        "lane": "TEXT DEFAULT 'code'",
        "docs_ok": "INTEGER DEFAULT 0",
        "outside_authors": "INTEGER DEFAULT 0",
        "top_author_share": "REAL DEFAULT 0",
        "first_timers": "INTEGER DEFAULT 0",
    },
}


def migrate(conn):
    """Add columns that newer code expects on an older database."""
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    # older rows: the attempt that opened the PR is the record of its run
    conn.execute("UPDATE prs SET run_id=(SELECT run_id FROM attempts a WHERE a.pr_url=prs.url)"
                 " WHERE run_id IS NULL")


def quality_by_run(conn, limit=10):
    """Opened, merged, closed unmerged and still open, per run.

    The number that matters is the wrong rate: of the PRs whose fate is known,
    how many were closed without merging. Open ones are neither.
    """
    rows = [dict(r) for r in conn.execute(
        "SELECT r.id run_id, r.started_at, r.status, r.target,"
        " (SELECT count(*) FROM prs p WHERE p.run_id=r.id) opened,"
        " (SELECT count(*) FROM prs p WHERE p.run_id=r.id AND p.state='merged') merged,"
        " (SELECT count(*) FROM prs p WHERE p.run_id=r.id AND p.state='closed') closed,"
        " (SELECT count(*) FROM prs p WHERE p.run_id=r.id AND p.state='open') open"
        " FROM runs r WHERE r.kind='daily' ORDER BY r.id DESC LIMIT ?", (limit,))]
    for r in rows:
        settled = (r["merged"] or 0) + (r["closed"] or 0)
        r["settled"] = settled
        r["wrong_rate"] = round(100.0 * (r["closed"] or 0) / settled, 1) if settled else None
    return rows


def quality_totals(conn):
    row = dict(conn.execute(
        "SELECT count(*) opened,"
        " sum(CASE WHEN state='merged' THEN 1 ELSE 0 END) merged,"
        " sum(CASE WHEN state='closed' THEN 1 ELSE 0 END) closed,"
        " sum(CASE WHEN state='open' THEN 1 ELSE 0 END) open FROM prs").fetchone())
    for k in ("merged", "closed", "open"):
        row[k] = row[k] or 0
    row["settled"] = row["merged"] + row["closed"]
    row["wrong_rate"] = round(100.0 * row["closed"] / row["settled"], 1) if row["settled"] else None
    return row


def init(path=None):
    config.ensure_dirs()
    with connect(path) as c:
        c.executescript(SCHEMA)
        migrate(c)


def event(conn, kind, detail="", repo=""):
    conn.execute("INSERT INTO events (at, kind, repo, detail) VALUES (?,?,?,?)", (now(), kind, repo, detail))


def kv_set(conn, k, v):
    conn.execute("INSERT INTO kv (k,v) VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))


def kv_get(conn, k, default=None):
    row = conn.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default
