"""The page he actually looks at: numbers, not individual PRs."""
import datetime as dt
import html
import json

from . import config, db

CSS = """
:root{--bg:#0f1115;--card:#171a21;--line:#262b36;--txt:#e6e8ee;--dim:#8b93a7;--good:#3ddc97;--bad:#ff6b6b;--warn:#ffb454;--acc:#6aa9ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
header{padding:20px 24px 8px;border-bottom:1px solid var(--line);display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px}
h1{font-size:18px;margin:0;font-weight:600;letter-spacing:.2px}
.sub{color:var(--dim);font-size:12px}
main{padding:18px 24px 60px;max-width:1200px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-bottom:22px}
@media (max-width:640px){main{padding:12px 10px 40px}header{padding:14px 12px 6px}table{font-size:12px}
.grid{grid-template-columns:repeat(2,1fr)}h1{font-size:16px}}
.k{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.k .v{font-size:26px;font-weight:600;line-height:1.1}
.k .l{color:var(--dim);font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin-top:4px}
.k.good .v{color:var(--good)}.k.bad .v{color:var(--bad)}.k.warn .v{color:var(--warn)}
h2{font-size:13px;text-transform:uppercase;letter-spacing:.08em;color:var(--dim);margin:26px 0 8px;font-weight:600}
table{width:100%;border-collapse:collapse;font-size:13px}
th{text-align:left;color:var(--dim);font-weight:500;font-size:11px;text-transform:uppercase;letter-spacing:.05em;padding:6px 8px;border-bottom:1px solid var(--line)}
td{padding:7px 8px;border-bottom:1px solid #1d2129;vertical-align:top}
tr:hover td{background:#1b1f27}
a{color:var(--acc);text-decoration:none}a:hover{text-decoration:underline}
.pill{display:inline-block;padding:1px 7px;border-radius:99px;font-size:11px;border:1px solid var(--line);color:var(--dim)}
.ok{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}
.note{color:var(--dim);font-size:12px;margin:6px 0 0}
.empty{color:var(--dim);padding:10px 8px;font-style:italic}
"""


def _q(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args)]


def collect(conn, today=None):
    today = today or dt.date.today().isoformat()
    # a run killed mid-flight never wrote its finish; say so rather than
    # showing "running" for days
    cutoff = (dt.datetime.now() - dt.timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%S")
    conn.execute("UPDATE runs SET status='interrupted', finished_at=COALESCE(finished_at, ?)"
                 " WHERE status='running' AND started_at < ?", (db.now(), cutoff))
    t0 = today + "T00:00"
    s = {}
    s["generated_at"] = db.now()
    s["opened_today"] = _q(conn, "SELECT count(*) c FROM prs WHERE created_at LIKE ?", (today + "%",))[0]["c"]
    s["merged_today"] = _q(conn, "SELECT count(*) c FROM prs WHERE merged_at LIKE ?", (today + "%",))[0]["c"]
    s["closed_today"] = _q(conn, "SELECT count(*) c FROM prs WHERE closed_at LIKE ?", (today + "%",))[0]["c"]
    s["opened_total"] = _q(conn, "SELECT count(*) c FROM prs")[0]["c"]
    s["merged_total"] = _q(conn, "SELECT count(*) c FROM prs WHERE state='merged'")[0]["c"]
    s["closed_total"] = _q(conn, "SELECT count(*) c FROM prs WHERE state='closed'")[0]["c"]
    s["open_now"] = _q(conn, "SELECT count(*) c FROM prs WHERE state='open'")[0]["c"]
    s["stuck_7"] = _q(conn, "SELECT count(*) c FROM prs WHERE state='open' AND stuck_days>=7")[0]["c"]
    s["stuck_30"] = _q(conn, "SELECT count(*) c FROM prs WHERE state='open' AND stuck_days>=30")[0]["c"]
    s["needs_change"] = _q(conn, "SELECT count(*) c FROM prs WHERE state='open' AND needs_change=1")[0]["c"]
    s["ci_red"] = _q(conn, "SELECT count(*) c FROM prs WHERE state='open' AND green=0")[0]["c"]
    s["pool_active"] = _q(conn, "SELECT count(*) c FROM repos WHERE status='active'")[0]["c"]
    s["pool_dropped"] = _q(conn, "SELECT count(*) c FROM repos WHERE status='dropped'")[0]["c"]
    s["repos_used"] = _q(conn, "SELECT count(DISTINCT repo) c FROM attempts WHERE outcome='opened'")[0]["c"]
    s["issues_engaged"] = _q(conn, "SELECT count(DISTINCT repo||'#'||issue_number) c FROM attempts WHERE outcome='opened'")[0]["c"]
    s["attempts_today"] = _q(conn, "SELECT count(*) c FROM attempts WHERE at LIKE ?", (today + "%",))[0]["c"]
    s["opened_today_att"] = _q(conn, "SELECT count(*) c FROM attempts WHERE at LIKE ? AND outcome='opened'",
                               (today + "%",))[0]["c"]
    s["dropped_today"] = _q(conn, "SELECT count(*) c FROM attempts WHERE at LIKE ? AND outcome!='opened'",
                            (today + "%",))[0]["c"]
    denom = s["opened_today_att"] + s["dropped_today"]
    s["drop_rate_today"] = round(100.0 * s["dropped_today"] / denom, 1) if denom else None
    s["drop_reasons"] = _q(conn,
        "SELECT stage, reason, count(*) c FROM attempts WHERE outcome!='opened' AND at LIKE ?"
        " GROUP BY stage, reason ORDER BY c DESC LIMIT 12", (today + "%",))
    s["drop_reasons_all"] = _q(conn,
        "SELECT stage, reason, count(*) c FROM attempts WHERE outcome!='opened'"
        " GROUP BY stage, reason ORDER BY c DESC LIMIT 12")
    s["runs"] = _q(conn, "SELECT * FROM runs ORDER BY id DESC LIMIT 10")
    s["last_run"] = s["runs"][0] if s["runs"] else None
    s["prs_today"] = _q(conn, "SELECT * FROM prs WHERE created_at LIKE ? ORDER BY created_at DESC", (today + "%",))
    s["prs_open"] = _q(conn, "SELECT * FROM prs WHERE state='open' ORDER BY stuck_days DESC LIMIT 60")
    s["prs_merged"] = _q(conn, "SELECT * FROM prs WHERE state='merged' ORDER BY merged_at DESC LIMIT 25")
    s["prs_closed"] = _q(conn, "SELECT * FROM prs WHERE state='closed' ORDER BY closed_at DESC LIMIT 25")
    s["pool_top"] = _q(conn, "SELECT * FROM repos WHERE status='active' ORDER BY score DESC LIMIT 30")
    s["recent_drops"] = _q(conn, "SELECT full_name, drop_reason, checked_at FROM repos WHERE status='dropped'"
                                 " ORDER BY checked_at DESC LIMIT 15")
    s["events"] = _q(conn, "SELECT * FROM events ORDER BY id DESC LIMIT 25")
    s["prs_7d"] = _q(conn, "SELECT substr(created_at,1,10) d, count(*) c FROM prs"
                          " GROUP BY d ORDER BY d DESC LIMIT 14")
    s["last_daily"] = db.kv_get(conn, "last_daily_run")
    s["model_ok"] = db.kv_get(conn, "model_ok")
    s["model_reason"] = db.kv_get(conn, "model_reason")
    s["model_checked_at"] = db.kv_get(conn, "model_checked_at")
    s["pool_refresh_started"] = db.kv_get(conn, "pool_refresh_started")
    s["rollout"] = db.kv_get(conn, "rollout", "staged")
    s["staged_batch"] = db.kv_get(conn, "staged_batch")
    s["pool_last_refresh"] = db.kv_get(conn, "pool_last_refresh")
    s["quality"] = db.quality_by_run(conn, 8)
    s["quality_total"] = db.quality_totals(conn)
    s["staged_cap"] = config.STAGED_CAP
    s["target"] = config.DAILY_TARGET
    s["model"] = {"id": config.MODEL_ID, "base": config.MODEL_BASE_URL}
    s["state"] = state_line(s)
    return s


DAILY_AT = "03:00 IST"


def state_line(s):
    """One sentence a person can read: what is happening and why."""
    run = s.get("last_run")
    refreshing = bool(s.get("pool_refresh_started")) and (
        not s.get("pool_last_refresh") or s["pool_refresh_started"] > s["pool_last_refresh"])
    bits = []
    if run and run.get("status") == "blocked":
        bits.append(("bad", f"Blocked - the last daily run did not open anything: {run.get('note') or 'no reason recorded'}"))
    elif not run:
        bits.append(("warn", f"No daily run yet. The daily job runs at {DAILY_AT}; "
                             f"nothing has been attempted, so nothing has been opened."))
    elif run.get("opened"):
        bits.append(("good", f"Last run opened {run['opened']} PRs at {(run.get('started_at') or '')[:16]}."))
    else:
        bits.append(("warn", f"Last run at {(run.get('started_at') or '')[:16]} opened nothing "
                             f"(status {run.get('status')})."))
    if s.get("model_ok") == "0":
        bits.append(("bad", f"Model calls are failing: {s.get('model_reason') or 'reason not recorded'} "
                            f"(checked {(s.get('model_checked_at') or '')[:16]})."))
    if refreshing:
        bits.append(("warn", f"The pool is refreshing right now - started {(s.get('pool_refresh_started') or '')[:16]}. "
                             f"Counts will move when it finishes."))
    elif s.get("pool_last_refresh"):
        bits.append(("", f"Pool last completed {(s['pool_last_refresh'])[:16]} with {s['pool_active']} active repos."))
    if s.get("rollout") != "full":
        bits.append(("warn", f"Staged rollout: the daily target is capped at {config.STAGED_CAP} "
                             f"until the first batch is reviewed and promoted. Staged batch: "
                             f"{s.get('staged_batch') or 'none yet'}."))
    return bits


def _card(value, label, cls=""):
    return f'<div class="k {cls}"><div class="v">{html.escape(str(value))}</div><div class="l">{html.escape(label)}</div></div>'


def _table(headers, rows, empty="nothing yet"):
    if not rows:
        return f'<div class="empty">{html.escape(empty)}</div>'
    out = ["<table><thead><tr>"] + [f"<th>{html.escape(h)}</th>" for h in headers] + ["</tr></thead><tbody>"]
    for r in rows:
        out.append("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _link(url, text):
    return f'<a href="{html.escape(url or "#")}" target="_blank" rel="noreferrer">{html.escape(text)}</a>'


def render(conn, today=None):
    s = collect(conn, today)
    parts = [f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
             f"<meta name='viewport' content='width=device-width, initial-scale=1'>"
             f"<title>prforge</title>"
             f"<meta http-equiv='refresh' content='300'><style>{CSS}</style></head><body>"]
    parts.append(f"<header><h1>prforge - daily PR automation</h1>"
                 f"<div class='sub'>generated {html.escape(s['generated_at'][:19])} - "
                 f"target {s['target']}/day - model {html.escape(s['model']['id'])} - "
                 f"pool refreshed {html.escape((s['pool_last_refresh'] or 'never')[:16])}</div></header><main>")

    parts.append("<div class='grid'>")
    parts.append(_card(f"{s['opened_today']}/{s['target']}", "opened today",
                       "good" if s["opened_today"] >= s["target"] else "warn"))
    parts.append(_card(s["merged_today"], "merged today", "good" if s["merged_today"] else ""))
    parts.append(_card(s["closed_today"], "closed unmerged today", "bad" if s["closed_today"] else ""))
    parts.append(_card(s["open_now"], "open now"))
    parts.append(_card(s["stuck_7"], "stuck > 7d", "warn" if s["stuck_7"] else ""))
    parts.append(_card(s["stuck_30"], "stuck > 30d", "bad" if s["stuck_30"] else ""))
    parts.append(_card(s["needs_change"], "needs a change", "warn" if s["needs_change"] else ""))
    parts.append(_card(s["ci_red"], "CI red", "bad" if s["ci_red"] else ""))
    parts.append(_card(s["issues_engaged"], "issues engaged"))
    parts.append(_card("n/a" if s["drop_rate_today"] is None else f"{s['drop_rate_today']}%", "drop rate today",
                       "warn" if s["drop_rate_today"] and s["drop_rate_today"] > 60 else ""))
    parts.append(_card(s["pool_active"], "pool size", "good" if s["pool_active"] >= config.POOL_MIN_SIZE else "bad"))
    parts.append(_card(s["merged_total"], "merged all time", "good" if s["merged_total"] else ""))
    qt = s["quality_total"]
    parts.append(_card("n/a" if qt["wrong_rate"] is None else f"{qt['wrong_rate']:.0f}%",
                       "wrong so far (closed unmerged of the settled)",
                       "bad" if (qt["wrong_rate"] or 0) >= 40 else ("warn" if qt["wrong_rate"] else "")))
    parts.append("</div>")

    parts.append("<h2>right and wrong, per run</h2>")
    parts.append(f"<div class='note'>&#9679; {qt['opened']} opened in total: {qt['merged']} merged, "
                 f"{qt['closed']} closed unmerged, {qt['open']} still open. "
                 f"The wrong rate counts only PRs whose fate is known.</div>")
    rows = []
    for q in s["quality"]:
        if not q["opened"]:
            continue
        rows.append([html.escape((q["started_at"] or "")[:16]),
                     str(q["opened"]), str(q["merged"]), str(q["closed"]), str(q["open"]),
                     "n/a" if q["wrong_rate"] is None else f"{q['wrong_rate']:.0f}%"])
    parts.append(_table(["run started", "opened", "merged", "closed unmerged", "open", "wrong rate"], rows,
                        "no PRs opened by a run yet"))

    parts.append("<h2>state</h2>")
    for cls, text in s["state"]:
        parts.append(f"<div class='note {cls}'>&#9679; {html.escape(text)}</div>")

    parts.append("<h2>today's PRs</h2>")
    rows = []
    for p in s["prs_today"]:
        rows.append([_link(p["url"], f"{p['repo']} #{p['number']}"),
                     html.escape((p["title"] or "")[:70]),
                     html.escape(p["state"]),
                     html.escape((p["ci_state"] or "-")),
                     html.escape((p["review_state"] or "-"))])
    parts.append(_table(["PR", "title", "state", "ci", "review"], rows, "no PRs opened today"))

    parts.append("<h2>open PRs, oldest first</h2>")
    rows = []
    for p in s["prs_open"]:
        cls = "bad" if (p["stuck_days"] or 0) >= 30 else ("warn" if (p["stuck_days"] or 0) >= 7 else "")
        rows.append([_link(p["url"], f"{p['repo']} #{p['number']}"),
                     f"<span class='{cls}'>{p['stuck_days'] or 0:.0f}d</span>",
                     html.escape((p["ci_state"] or "-")),
                     html.escape((p["review_state"] or "-")),
                     str(p["fix_rounds"] or 0)])
    parts.append(_table(["PR", "age", "ci", "review", "fix rounds"], rows, "nothing open"))

    parts.append("<h2>why candidates were dropped today</h2>")
    rows = [[html.escape(r["stage"]), html.escape((r["reason"] or "")[:80]), str(r["c"])] for r in s["drop_reasons"]]
    parts.append(_table(["stage", "reason", "count"], rows, "no drops recorded today"))

    parts.append("<h2>merged</h2>")
    rows = [[_link(p["url"], f"{p['repo']} #{p['number']}"), html.escape((p["title"] or "")[:60]),
             html.escape((p["merged_at"] or "")[:16])] for p in s["prs_merged"]]
    parts.append(_table(["PR", "title", "merged"], rows, "no merges yet"))

    parts.append("<h2>closed unmerged</h2>")
    rows = [[_link(p["url"], f"{p['repo']} #{p['number']}"),
             html.escape((p["close_reason"] or "")[:90])] for p in s["prs_closed"]]
    parts.append(_table(["PR", "reason"], rows, "none"))

    parts.append("<h2>pool (top by score)</h2>")
    rows = [[html.escape(r["full_name"]), html.escape(r["language"] or ""),
             str(r["outside_merged"]), f"{100*(r['outside_rate'] or 0):.0f}%",
             str(r["open_good_issues"]), str(r["prs_opened"]), str(r["prs_merged"]), f"{r['score']:.0f}"]
            for r in s["pool_top"]]
    parts.append(_table(["repo", "lang", "outside merges", "outside rate", "open issues", "PRs", "merged", "score"], rows))

    parts.append("<h2>recently dropped from the pool</h2>")
    rows = [[html.escape(r["full_name"]), html.escape((r["drop_reason"] or "")[:60]),
             html.escape((r["checked_at"] or "")[:10])] for r in s["recent_drops"]]
    parts.append(_table(["repo", "reason", "when"], rows))

    parts.append("<h2>runs</h2>")
    rows = [[html.escape((r["started_at"] or "")[:16]), html.escape(r["kind"]), str(r["target"] or ""),
             str(r["opened"]), str(r["dropped"]), html.escape(r["status"] or ""),
             html.escape((r["note"] or "")[:60])] for r in s["runs"]]
    parts.append(_table(["started", "kind", "target", "opened", "dropped", "status", "note"], rows))

    parts.append("<h2>PRs opened per day</h2>")
    rows = [[html.escape(r["d"]), str(r["c"])] for r in s["prs_7d"]]
    parts.append(_table(["day", "opened"], rows))

    parts.append("<h2>events</h2>")
    rows = [[html.escape((e["at"] or "")[:16]), html.escape(e["kind"]), html.escape(e["repo"] or ""),
             html.escape((e["detail"] or "")[:90])] for e in s["events"]]
    parts.append(_table(["when", "kind", "repo", "detail"], rows))

    parts.append("</main></body></html>")
    return "".join(parts), s


def write(conn, today=None):
    config.ensure_dirs()
    page, stats = render(conn, today)
    (config.SITE / "index.html").write_text(page, encoding="utf-8")
    (config.SITE / "stats.json").write_text(json.dumps(stats, indent=2, default=str), encoding="utf-8")
    return config.SITE / "index.html"
