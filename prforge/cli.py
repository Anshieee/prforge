"""Command line: the only entry point the systemd units call."""
import argparse
import json
import os
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from . import analytics, config, daily, db, digest, monitor, pool
from .github import GitHub
from .model import Model


def cmd_init(args):
    db.init()
    print(f"database: {config.DB_PATH}")
    print(json.dumps(config.redacted(), indent=2))


def cmd_pool(args):
    db.init()
    gh = GitHub()
    result = pool.refresh(gh, days=args.days, limit=args.limit, workers=args.workers)
    print(json.dumps(result, indent=2))


def cmd_daily(args):
    db.init()
    result = daily.run_daily(target=args.target, dry_run=args.dry_run,
                             budget_minutes=args.budget_minutes)
    print(json.dumps(result, indent=2))
    with db.connect() as conn:
        analytics.write(conn)


def cmd_monitor(args):
    db.init()
    result = monitor.run_monitor(fix=not args.no_fix)
    print(json.dumps(result, indent=2))
    with db.connect() as conn:
        analytics.write(conn)


def cmd_analytics(args):
    db.init()
    if not getattr(args, "no_probe", False):
        model = Model()
        ok, reason = model.available()
        with db.connect() as conn:
            db.kv_set(conn, "model_ok", "1" if ok else "0")
            db.kv_set(conn, "model_reason", reason)
            db.kv_set(conn, "model_checked_at", db.now())
    with db.connect() as conn:
        path = analytics.write(conn)
    print(f"wrote {path}")


def cmd_digest(args):
    db.init()
    with db.connect() as conn:
        path = digest.write(conn, weeks_back=args.weeks_back, notify=not args.no_notify)
    print(f"wrote {path}")


def cmd_promote(args):
    """Allow the full daily target. Only after the staged batch has been reviewed."""
    db.init()
    with db.connect() as conn:
        staged = db.kv_get(conn, "staged_batch")
        opened = conn.execute("SELECT count(*) FROM prs").fetchone()[0]
        db.kv_set(conn, "rollout", "full")
        db.event(conn, "rollout_promoted", f"staged={staged or 'none'} total_prs={opened}")
    print(json.dumps({"rollout": "full", "staged_batch": staged, "prs_total": opened,
                      "target": config.DAILY_TARGET}, indent=2))


def cmd_rollout(args):
    db.init()
    with db.connect() as conn:
        print(json.dumps({"rollout": db.kv_get(conn, "rollout", "staged"),
                          "first_batch_size": config.FIRST_BATCH_SIZE,
                          "staged_batch": db.kv_get(conn, "staged_batch"),
                          "target": config.DAILY_TARGET}, indent=2))


def cmd_doctor(args):
    db.init()
    gh = GitHub()
    out = {"config": config.redacted()}
    try:
        me = gh.get("/user")
        out["github"] = {"login": me.get("login"), "ok": True}
    except Exception as e:
        out["github"] = {"ok": False, "error": str(e)}
    model = Model()
    ok, reason = model.available()
    out["model"] = {"id": model.model, "base": model.base_url, "ok": ok, "reason": reason}
    with db.connect() as conn:
        out["pool_active"] = conn.execute("SELECT count(*) FROM repos WHERE status='active'").fetchone()[0]
        out["prs_open"] = conn.execute("SELECT count(*) FROM prs WHERE state='open'").fetchone()[0]
        out["last_daily"] = db.kv_get(conn, "last_daily_run")
    print(json.dumps(out, indent=2))
    return 0 if out["github"].get("ok") else 1


def cmd_status(args):
    db.init()
    with db.connect() as conn:
        s = analytics.collect(conn)
    keys = ["opened_today", "merged_today", "closed_today", "open_now", "stuck_7", "stuck_30",
            "needs_change", "ci_red", "pool_active", "drop_rate_today", "issues_engaged"]
    print(json.dumps({k: s[k] for k in keys}, indent=2))


def cmd_serve(args):
    config.ensure_dirs()
    with db.connect() as conn:
        analytics.write(conn)
    os.chdir(config.SITE)

    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"serving {config.SITE} on http://{args.host}:{args.port}")
    httpd.serve_forever()


def main(argv=None):
    p = argparse.ArgumentParser(prog="prforge", description="daily pull-request automation")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init").set_defaults(func=cmd_init)

    sp = sub.add_parser("pool-refresh")
    sp.add_argument("--days", type=int, default=10)
    sp.add_argument("--limit", type=int, default=None)
    sp.add_argument("--workers", type=int, default=4)
    sp.set_defaults(func=cmd_pool)

    sp = sub.add_parser("daily")
    sp.add_argument("--target", type=int, default=None)
    sp.add_argument("--dry-run", action="store_true")
    sp.add_argument("--budget-minutes", type=int, default=480)
    sp.set_defaults(func=cmd_daily)

    sp = sub.add_parser("monitor")
    sp.add_argument("--no-fix", action="store_true")
    sp.set_defaults(func=cmd_monitor)

    sp = sub.add_parser("analytics")
    sp.add_argument("--no-probe", action="store_true", help="do not call the model, just rebuild the page")
    sp.set_defaults(func=cmd_analytics)

    sp = sub.add_parser("digest")
    sp.add_argument("--weeks-back", type=int, default=0)
    sp.add_argument("--no-notify", action="store_true")
    sp.set_defaults(func=cmd_digest)

    sub.add_parser("promote").set_defaults(func=cmd_promote)
    sub.add_parser("rollout").set_defaults(func=cmd_rollout)
    sub.add_parser("doctor").set_defaults(func=cmd_doctor)
    sub.add_parser("status").set_defaults(func=cmd_status)

    sp = sub.add_parser("serve")
    sp.add_argument("--host", default=config.WEB_HOST)
    sp.add_argument("--port", type=int, default=config.WEB_PORT)
    sp.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
