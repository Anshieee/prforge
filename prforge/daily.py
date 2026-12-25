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


def _workdir(run_id, full_name):
    return os.path.join(config.WORK, "candidates", f"{run_id}-{full_name.replace('/', '__')}")


def _dir_size(path):
    total = 0
    for base, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total


def _try_repo(conn, run_id, repo_row, gh, model, dry_run, log):
    """One candidate, start to finish. Returns (outcome, (stage, detail)).
    The work directory is always removed before returning."""
    name = repo_row["full_name"]
    workdir = _workdir(run_id, name)
    issue = None
    try:
        # 1. fresh policy check: rules change, so trust nothing older than today
        pol = policy.analyze(policy.fetch_texts(gh, name))
        if pol.ai != "ok":
            conn.execute("UPDATE repos SET status='dropped', drop_reason=? WHERE full_name=?",
                         (f"ai_policy:{pol.ai}", name))
            return "dropped", ("policy", f"ai_policy:{pol.ai}")
        if pol.needs_permission:
            conn.execute("UPDATE repos SET status='dropped', drop_reason='claim_required' WHERE full_name=?",
                         (name,))
            return "dropped", ("policy", "claim_required")

        # 2. an issue with no linked PR and no competing claim
        issue = issue_mod.pick(gh, name)
        if not issue:
            return "dropped", ("issue", "no_free_issue")

        # 3. clone, then prove the baseline suite is green before touching anything
        root = os.path.join(workdir, "repo")
        gitutil.clone(name, root)
        spec = verify.detect(root)
        if not spec:
            return "dropped", ("tests", "no_test_runner_detected")
        baseline = verify.verify(root, spec, workdir=workdir)
        if not baseline["ok"]:
            return "dropped", ("tests", baseline["reason"])

        if dry_run:
            return "dropped", ("model", "dry_run: gate passed up to the model")

        # 4. patch
        patch, info = fixgen.generate(model, root, issue)
        if not patch:
            return "dropped", ("model", info.get("reason", "no_patch"))
        applied, err = gitutil.apply_patch(root, patch)
        if not applied:
            patch, info2 = fixgen.generate(model, root, issue, files=info.get("files"),
                                           feedback=f"git apply failed: {err}")
            if not patch:
                return "dropped", ("patch", f"apply_failed:{err[:160]}")
            info = info2
            applied, err = gitutil.apply_patch(root, patch)
            if not applied:
                return "dropped", ("patch", f"apply_failed:{err[:160]}")

        # 5. the patched tree must pass the same suite
        code, out = verify.run(root, spec, workdir=workdir)
        summary = verify.summarize(out)
        if code != 0:
            return "dropped", ("tests", f"patched_tests_failed:{code}")
        test_summary = (f"`{' '.join(spec['test'])}` on the patched tree: "
                        f"{summary['passed']} passed, {summary['failed']} failed "
                        f"(baseline {baseline['summary'].get('passed')} passed)")

        # 6. publish
        result = publish.publish(gh, repo_row, issue, patch, info, test_summary, workdir,
                                 model_id=config.MODEL_ID)
        conn.execute(
            "INSERT INTO prs (repo, number, url, issue_number, branch, title, state, created_at,"
            " last_checked_at) VALUES (?,?,?,?,?,?,'open',?,?)",
            (name, result["pr_number"], result["pr_url"], issue["number"], result["branch"],
             issue["title"], db.now(), db.now()))
        conn.execute("UPDATE repos SET prs_opened=prs_opened+1, last_used_at=? WHERE full_name=?",
                     (db.now(), name))
        result["issue_number"] = issue["number"]
        result["test_summary"] = test_summary
        return "opened", ("opened", result)
    except ModelUnavailable as e:
        return "blocked", ("model", str(e)[:200])
    except Exception as e:  # noqa: BLE001 - one repo must never stop the run
        return "dropped", ("error", f"{type(e).__name__}: {e}"[:200])
    finally:
        size = _dir_size(workdir) if os.path.isdir(workdir) else 0
        gitutil.cleanup(workdir)
        if size > 200 * 1024 * 1024:
            log(f"workdir for {name} peaked at {size // (1024 * 1024)} MB and was removed")


def run_daily(target=None, dry_run=False, budget_minutes=480, log=print, gh=None, model=None, db_path=None):
    config.ensure_dirs()
    target = target or config.DAILY_TARGET
    gh = gh or GitHub()
    model = model or Model()
    started = time.time()
    deadline = started + budget_minutes * 60

    # no stale build output from a previous crash may survive into this run
    stale = os.path.join(config.WORK, "candidates")
    if os.path.isdir(stale):
        for entry in os.listdir(stale):
            gitutil.cleanup(os.path.join(stale, entry))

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

        rollout = db.kv_get(conn, "rollout", "staged")
        if rollout != "full":
            staged_cap = min(target, config.FIRST_BATCH_SIZE)
            log(f"staged rollout: target {target} capped to {staged_cap} until the first batch is reviewed")
            target = staged_cap
            conn.execute("UPDATE runs SET target=?, note=? WHERE id=?",
                         (target, "staged first batch", run_id))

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
            outcome, (stage, payload) = _try_repo(conn, run_id, repo_row, gh, model, dry_run, log)
            if outcome == "opened":
                _attempt(conn, run_id, name, payload.get("issue_number"), "opened", "opened", "pr_opened",
                         model=config.MODEL_ID, branch=payload["branch"],
                         pr_number=payload["pr_number"], pr_url=payload["pr_url"],
                         test_summary=payload.get("test_summary"),
                         duration_s=round(time.time() - attempt_started, 1))
                used_today.add(name)
                opened += 1
                log(f"opened {opened}/{target}: {name} -> {payload['pr_url']}")
            elif outcome == "blocked":
                _attempt(conn, run_id, name, None, stage, "error", payload)
                conn.execute("UPDATE runs SET status='blocked', note=? WHERE id=?",
                             (f"model unavailable: {payload}", run_id))
                log(f"BLOCKED mid-run: {payload}")
                break
            else:
                _attempt(conn, run_id, name, None, stage, "dropped", payload,
                         duration_s=round(time.time() - attempt_started, 1))
                dropped += 1

        if rollout != "full" and opened:
            db.kv_set(conn, "staged_batch", f"run {run_id}: {opened} PRs")
            db.event(conn, "staged_batch_ready",
                     f"run {run_id} opened {opened}; review before promoting to {config.DAILY_TARGET}")
            log(f"STAGED: {opened} PRs opened for review; promotion is `prforge.cli promote`")
        status = "ok" if opened >= target else ("partial" if opened else "empty")
        conn.execute("UPDATE runs SET finished_at=?, opened=?, dropped=?, status=? WHERE id=?",
                     (db.now(), opened, dropped, status, run_id))
        db.kv_set(conn, "last_daily_run", db.now())
        log(f"daily run {run_id} finished: opened={opened} dropped={dropped} status={status}")
        return {"run_id": run_id, "status": status, "opened": opened, "dropped": dropped, "target": target}
