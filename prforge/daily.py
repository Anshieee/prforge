"""The daily loop: pick repos, pick issues, fix, verify, open one PR per repo."""
import datetime as dt
import os
import random
import time

from . import config, db, fixgen, gitutil, issues as issue_mod, policy, pool, publish, verify
from .github import GitHub, GitHubError
from .model import Model, ModelUnavailable


def _attempt(conn, run_id, repo, issue_number, stage, outcome, reason="", **kw):
    conn.execute(
        "INSERT INTO attempts (run_id, repo, issue_number, stage, outcome, reason, model, branch,"
        " pr_number, pr_url, test_summary, duration_s, at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, repo, issue_number, stage, outcome, reason[:500], kw.get("model"), kw.get("branch"),
         kw.get("pr_number"), kw.get("pr_url"), kw.get("test_summary"), kw.get("duration_s"), db.now()))
    db.event(conn, f"attempt_{outcome}", f"{stage}: {reason}"[:300], repo or "")


def today():
    return dt.date.today().isoformat()


def run_daily(target=None, dry_run=False, budget_minutes=480, log=print, gh=None, model=None, db_path=None):
    config.ensure_dirs()
    target = target or config.DAILY_TARGET
    gh = gh or GitHub()
    model = model or Model()
    started = time.time()
    deadline = started + budget_minutes * 60

    ok, reason = (True, "dry_run") if dry_run else model.available()
    with db.connect(db_path) as conn:
        cur = conn.execute("INSERT INTO runs (kind, started_at, target, status, note) VALUES (?,?,?,?,?)",
                           ("daily", db.now(), target, "running", ""))
        run_id = cur.lastrowid
        if not ok:
            conn.execute("UPDATE runs SET status='blocked', finished_at=?, note=? WHERE id=?",
                         (db.now(), f"model unavailable: {reason}", run_id))
            db.event(conn, "run_blocked", f"model unavailable: {reason}")
            log(f"BLOCKED: model unavailable -> {reason}")
            return {"run_id": run_id, "status": "blocked", "reason": reason, "opened": 0}

        used_today = {r["repo"] for r in conn.execute(
            "SELECT DISTINCT repo FROM attempts WHERE at LIKE ? AND outcome='opened'", (today() + "%",))}
        repos = pool.active_repos(conn)
        random.shuffle(repos)
        repos.sort(key=lambda r: -r["score"])
        opened = dropped = 0
        log(f"daily run {run_id}: target={target} pool={len(repos)} already_used_today={len(used_today)}")

        for repo_row in repos:
            if opened >= target or time.time() > deadline:
                break
            name = repo_row["full_name"]
            if name in used_today or not pool.cooldown_ok(repo_row):
                continue
            attempt_started = time.time()
            issue = None
            try:
                # 1. fresh policy check: rules change, so trust nothing older than today
                texts = policy.fetch_texts(gh, name)
                pol = policy.analyze(texts)
                if pol.ai != "ok":
                    _attempt(conn, run_id, name, None, "policy", "dropped", f"ai_policy:{pol.ai}")
                    conn.execute("UPDATE repos SET status='dropped', drop_reason=? WHERE full_name=?",
                                 (f"ai_policy:{pol.ai}", name))
                    dropped += 1
                    continue
                if pol.needs_permission:
                    _attempt(conn, run_id, name, None, "policy", "dropped", "claim_required")
                    conn.execute("UPDATE repos SET status='dropped', drop_reason='claim_required' WHERE full_name=?",
                                 (name,))
                    dropped += 1
                    continue
                # 2. an issue with no linked PR and no competing claim
                issue = issue_mod.pick(gh, name)
                if not issue:
                    _attempt(conn, run_id, name, None, "issue", "dropped", "no_free_issue")
                    dropped += 1
                    continue
                # 3. clone and check the baseline suite is green
                workdir = os.path.join(config.DATA, "clones", f"{run_id}-{name.replace('/', '__')}")
                root = os.path.join(workdir, "repo")
                gitutil.clone(name, root)
                spec = verify.detect(root)
                if not spec:
                    _attempt(conn, run_id, name, issue["number"], "tests", "dropped", "no_test_runner_detected")
                    dropped += 1
                    gitutil.cleanup(workdir)
                    continue
                baseline = verify.verify(root, spec)
                if not baseline["ok"]:
                    _attempt(conn, run_id, name, issue["number"], "tests", "dropped", baseline["reason"],
                             test_summary=str(baseline.get("summary"))[:200])
                    dropped += 1
                    gitutil.cleanup(workdir)
                    continue
                # 4. patch
                if dry_run:
                    _attempt(conn, run_id, name, issue["number"], "model", "dropped", "dry_run",
                             test_summary=f"baseline {baseline['summary'].get('passed')} passed")
                    dropped += 1
                    gitutil.cleanup(workdir)
                    continue
                patch, info = fixgen.generate(model, root, issue)
                if not patch:
                    _attempt(conn, run_id, name, issue["number"], "model", "dropped", info.get("reason", "no_patch"))
                    dropped += 1
                    gitutil.cleanup(workdir)
                    continue
                applied, err = gitutil.apply_patch(root, patch)
                if not applied:
                    patch, info2 = fixgen.generate(model, root, issue, files=info.get("files"),
                                                   feedback=f"git apply failed: {err}")
                    if not patch:
                        _attempt(conn, run_id, name, issue["number"], "patch", "dropped",
                                 f"apply_failed:{err[:200]}")
                        dropped += 1
                        gitutil.cleanup(workdir)
                        continue
                    info = info2
                    applied, err = gitutil.apply_patch(root, patch)
                    if not applied:
                        _attempt(conn, run_id, name, issue["number"], "patch", "dropped", f"apply_failed:{err[:200]}")
                        dropped += 1
                        gitutil.cleanup(workdir)
                        continue
                # 5. the patched tree must pass the same suite
                code, out = verify.run(root, spec)
                summary = verify.summarize(out)
                if code != 0:
                    _attempt(conn, run_id, name, issue["number"], "tests", "dropped",
                             f"patched_tests_failed:{code}", test_summary=str(summary)[:300])
                    dropped += 1
                    gitutil.cleanup(workdir)
                    continue
                test_summary = (f"`{' '.join(spec['test'])}` on the patched tree: "
                                f"{summary['passed']} passed, {summary['failed']} failed "
                                f"(baseline {baseline['summary'].get('passed')} passed)")
                # 6. publish
                result = publish.publish(gh, repo_row, issue, patch, info, test_summary,
                                         workdir, model_id=config.MODEL_ID)
                conn.execute(
                    "INSERT INTO prs (repo, number, url, issue_number, branch, title, state, created_at,"
                    " last_checked_at) VALUES (?,?,?,?,?,?,'open',?,?)",
                    (name, result["pr_number"], result["pr_url"], issue["number"], result["branch"],
                     issue["title"], db.now(), db.now()))
                conn.execute("UPDATE repos SET prs_opened=prs_opened+1, last_used_at=? WHERE full_name=?",
                             (db.now(), name))
                _attempt(conn, run_id, name, issue["number"], "opened", "opened", "pr_opened",
                         model=config.MODEL_ID, branch=result["branch"], pr_number=result["pr_number"],
                         pr_url=result["pr_url"], test_summary=test_summary,
                         duration_s=round(time.time() - attempt_started, 1))
                used_today.add(name)
                opened += 1
                log(f"opened {opened}/{target}: {name} #{issue['number']} -> {result['pr_url']}")
                gitutil.cleanup(workdir)
            except ModelUnavailable as e:
                _attempt(conn, run_id, name, (issue or {}).get("number"), "model", "error", str(e)[:200])
                conn.execute("UPDATE runs SET status='blocked', note=? WHERE id=?", (f"model unavailable: {e}", run_id))
                log(f"BLOCKED mid-run: {e}")
                break
            except (GitHubError, gitutil.GitError, Exception) as e:  # noqa: BLE001 - one repo must not stop the run
                _attempt(conn, run_id, name, (issue or {}).get("number"), "error", "error",
                         f"{type(e).__name__}: {e}"[:300])
                dropped += 1
                continue

        status = "ok" if opened >= target else ("partial" if opened else "empty")
        conn.execute("UPDATE runs SET finished_at=?, opened=?, dropped=?, status=? WHERE id=?",
                     (db.now(), opened, dropped, status, run_id))
        db.kv_set(conn, "last_daily_run", db.now())
        log(f"daily run {run_id} finished: opened={opened} dropped={dropped} status={status}")
        return {"run_id": run_id, "status": status, "opened": opened, "dropped": dropped, "target": target}
