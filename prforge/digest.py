"""Weekly digest: the numbers, the blockers, nothing else."""
import datetime as dt
import json
import urllib.request

from . import config, db


def build(conn, weeks_back=0):
    today = dt.date.today()
    start = today - dt.timedelta(days=7 * (weeks_back + 1))
    end = today - dt.timedelta(days=7 * weeks_back)
    s0, s1 = start.isoformat(), end.isoformat()
    one = lambda sql, args=(): conn.execute(sql, args).fetchone()[0]  # noqa: E731
    opened = one("SELECT count(*) FROM prs WHERE substr(created_at,1,10) BETWEEN ? AND ?", (s0, s1))
    merged = one("SELECT count(*) FROM prs WHERE substr(merged_at,1,10) BETWEEN ? AND ?", (s0, s1))
    closed = one("SELECT count(*) FROM prs WHERE substr(closed_at,1,10) BETWEEN ? AND ?", (s0, s1))
    attempts = one("SELECT count(*) FROM attempts WHERE substr(at,1,10) BETWEEN ? AND ?", (s0, s1))
    drops = one("SELECT count(*) FROM attempts WHERE outcome!='opened' AND substr(at,1,10) BETWEEN ? AND ?", (s0, s1))
    reasons = [dict(r) for r in conn.execute(
        "SELECT stage, reason, count(*) c FROM attempts WHERE outcome!='opened'"
        " AND substr(at,1,10) BETWEEN ? AND ? GROUP BY stage, reason ORDER BY c DESC LIMIT 8", (s0, s1))]
    open_now = one("SELECT count(*) FROM prs WHERE state='open'")
    stuck = one("SELECT count(*) FROM prs WHERE state='open' AND stuck_days>=7")
    stuck30 = one("SELECT count(*) FROM prs WHERE state='open' AND stuck_days>=30")
    needs = one("SELECT count(*) FROM prs WHERE state='open' AND needs_change=1")
    pool = one("SELECT count(*) FROM repos WHERE status='active'")
    merged_list = [dict(r) for r in conn.execute(
        "SELECT repo, number, url, title FROM prs WHERE substr(merged_at,1,10) BETWEEN ? AND ?"
        " ORDER BY merged_at DESC", (s0, s1))]
    last_run = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    quality = db.quality_by_run(conn, 7)
    qt = db.quality_totals(conn)
    lines = [f"# prforge weekly digest - {s0} to {s1}", ""]
    lines.append(f"**{opened} PRs opened, {merged} merged, {closed} closed unmerged** "
                 f"(target {config.DAILY_TARGET}/day, {config.DAILY_TARGET*7}/week)")
    lines.append("")
    lines.append(f"- attempts: {attempts}, dropped: {drops}"
                 + (f" ({100.0*drops/attempts:.0f}% drop rate)" if attempts else ""))
    lines.append(f"- open now: {open_now} - stuck >7d: {stuck} - stuck >30d: {stuck30} - needs a change: {needs}")
    lines.append(f"- pool: {pool} repos")
    if qt["settled"]:
        lines.append(f"- right vs wrong: {qt['merged']} merged, {qt['closed']} closed unmerged, "
                     f"{qt['open']} still open - wrong rate {qt['wrong_rate']:.0f}% of the settled ones")
    if any(q["opened"] for q in quality):
        lines += ["", "## right and wrong, per run"]
        for q in quality:
            if not q["opened"]:
                continue
            rate = "n/a" if q["wrong_rate"] is None else f"{q['wrong_rate']:.0f}% wrong"
            lines.append(f"- run {q['run_id']} ({(q['started_at'] or '')[:16]}): opened {q['opened']}, "
                         f"merged {q['merged']}, closed unmerged {q['closed']}, open {q['open']} - {rate}")
    if last_run and last_run["status"] == "blocked":
        lines.append("")
        lines.append(f"**blocker:** {last_run['note']}")
    if reasons:
        lines += ["", "## why candidates were dropped"]
        lines += [f"- {r['stage']}: {r['reason']} - {r['c']}" for r in reasons]
    if merged_list:
        lines += ["", "## merged"]
        lines += [f"- {m['repo']} #{m['number']} - {m['title']} - {m['url']}" for m in merged_list]
    return "\n".join(lines) + "\n"


def write(conn, weeks_back=0, notify=True):
    config.ensure_dirs()
    text = build(conn, weeks_back)
    week = dt.date.today().isocalendar()
    path = config.DATA / "digest" / f"{week[0]}-W{week[1]:02d}.md"
    path.write_text(text, encoding="utf-8")
    (config.SITE / "digest.md").write_text(text, encoding="utf-8")
    if notify and config.NTFY_URL:
        try:
            req = urllib.request.Request(config.NTFY_URL, data=text.encode(),
                                         headers={"Title": "prforge weekly digest", "Tags": "chart_with_upwards_trend"})
            urllib.request.urlopen(req, timeout=20).read()
        except Exception:
            pass
    return path
