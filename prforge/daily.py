"""The daily loop: pick repos, pick issues, fix, verify, open one PR per repo."""
import datetime as dt
import json
import os
import random
import shutil
import threading
import time

from . import config, db, docs_lane, fixgen, gitutil, issues as issue_mod, policy, pool, publish, verify
from .github import GitHub, GitHubError
from .model import Model, ModelUnavailable


def free_bytes(path=None):
    """Free space where the work trees live."""
    try:
        return shutil.disk_usage(str(path or config.ROOT)).free
    except OSError:
        return None


def _attempt(conn, run_id, repo, issue_number, stage, outcome, reason="", **kw):
    conn.execute(
        "INSERT INTO attempts (run_id, repo, issue_number, stage, outcome, reason, model, branch,"
        " pr_number, pr_url, test_summary, duration_s, at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, repo, issue_number, stage, outcome, reason[:500], kw.get("model"), kw.get("branch"),
         kw.get("pr_number"), kw.get("pr_url"), kw.get("test_summary"), kw.get("duration_s"), db.now()))
    db.event(conn, f"attempt_{outcome}", f"{stage}: {reason}"[:300], repo or "")
    # commit per attempt: a long run must be readable while it runs, and a crash
    # must not erase the evidence of what was already decided
    conn.commit()


def today():
    return dt.date.today().isoformat()


def _note_test_failure(conn, full_name, reason):
    """A repo whose suite we cannot run is paused after two tries, not retried
    every day at several minutes a go."""
    row = conn.execute("SELECT test_failures FROM repos WHERE full_name=?", (full_name,)).fetchone()
    count = (row["test_failures"] if row else 0) + 1
    # not a reason to shrink anything: the repo keeps its place, it is simply
    # tried after the ones whose suites have worked before
    conn.execute("UPDATE repos SET test_failures=? WHERE full_name=?", (count, full_name))
    conn.commit()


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


RETRY_NUDGE = ("\n\nYour previous reply did not contain a unified diff. Reply with one "
               "```diff block only: a/ and b/ paths, @@ hunk header, then the changed lines.")

DOCS_SYSTEM = """You are fixing one documentation defect in a real repository.

Rules, all mandatory:
- Change exactly the one thing described. Do not reformat, do not reorder, do not touch other lines.
- Touch one file only, the file named in the request.
- If a link is dead, replace it with the correct current URL if you know it with confidence; if you do not, remove the link and keep the sentence readable. Never invent a URL.
- If a flag or path does not exist, remove the reference or correct it to what the code actually has.
- Output exactly one unified diff inside a single ```diff fenced block, using a/ and b/ prefixes, and nothing else."""


def _try_docs(conn, run_id, repo_row, gh, model, dry_run, log):
    """Lane two: a documentation defect that a machine can check."""
    name = repo_row["full_name"]
    workdir = _workdir(run_id, name)
    try:
        pol = policy.analyze(policy.fetch_texts(gh, name))
        if pol.ai != "ok":
            conn.execute("UPDATE repos SET status='dropped', drop_reason=? WHERE full_name=?",
                         (f"ai_policy:{pol.ai}", name))
            return "dropped", ("policy", f"ai_policy:{pol.ai}")
        if pol.needs_permission:
            conn.execute("UPDATE repos SET status='dropped', drop_reason='claim_required' WHERE full_name=?",
                         (name,))
            return "dropped", ("policy", "claim_required")
        _attempt(conn, run_id, name, None, "policy", "pass",
                 f"ai={pol.ai} claim={pol.needs_permission} disclosure={pol.disclosure_required} :: "
                 + " | ".join(pol.reasons)[:400])

        root = os.path.join(workdir, "repo")
        gitutil.clone(name, root, depth=1)
        defects = docs_lane.find_defects(root, check_links=True, max_links=15)
        if not defects:
            return "dropped", ("docs", "no_mechanical_docs_defect")
        defect = defects[0]
        if dry_run:
            return "dropped", ("docs", f"dry_run: {defect.kind} in {defect.path}:{defect.line}")

        prompt = docs_lane.prompt_for(defect, root)
        patch, err, feedback = None, None, ""
        for _ in range(2):
            reply = model.chat([{"role": "system", "content": DOCS_SYSTEM},
                                {"role": "user", "content": prompt + feedback}], max_tokens=2000)
            patch, err = fixgen.parse_diff(reply)
            if not patch:
                feedback = "\n\nYour previous reply was rejected: " + (err or "no diff") + RETRY_NUDGE
                continue
            ok, info = fixgen.check_diff(patch, allow_deletions=True)
            if not ok:
                patch, err = None, info
                feedback = "\n\nYour previous reply was rejected: " + str(info) + RETRY_NUDGE
                continue
            rep = fixgen.report(info)
            touched = rep.get("files") or []
            if len(set(touched)) != 1 or touched[0] != defect.path:
                patch, err = None, f"docs_fix_touched_wrong_files:{touched}"
                feedback = ("\n\nYour previous reply changed " + ", ".join(touched) +
                            ". Change only " + defect.path + " and nothing else.")
                continue
            if (rep.get("added", 0) + rep.get("removed", 0)) > 12:
                patch, err = None, "docs_fix_too_large"
                feedback = "\n\nYour previous reply was too large. Make the smallest possible edit."
                continue
            applied, aerr = gitutil.apply_patch(root, patch)
            if not applied:
                patch, err = None, f"apply_failed:{aerr[:120]}"
                gitutil.reset_tree(root)
                feedback = ("\n\nYour previous diff did not apply: " + " ".join(aerr.split())[:150] +
                            ". Output one valid unified diff with correct @@ line counts.")
                continue
            ok, evidence = docs_lane.verify_fix(root, defect)
            if not ok:
                patch, err = None, f"docs_check_failed:{evidence}"
                gitutil.reset_tree(root)
                feedback = ("\n\nAfter applying your diff the mechanical check failed: " + evidence +
                            ". Fix exactly that.")
                continue
            break
        if not patch:
            return "dropped", ("docs", err or "no_diff")
        result = publish.publish_docs(gh, repo_row, defect, patch, evidence, workdir)
        conn.execute(
            "INSERT INTO prs (repo, number, url, issue_number, branch, title, state, created_at,"
            " last_checked_at, run_id) VALUES (?,?,?,?,?,?,'open',?,?,?)",
            (name, result["pr_number"], result["pr_url"], None, result["branch"],
             publish.docs_title(defect), db.now(), db.now(), run_id))
        conn.execute("UPDATE repos SET prs_opened=prs_opened+1, last_used_at=? WHERE full_name=?",
                     (db.now(), name))
        result["test_summary"] = f"mechanical: {evidence}"
        return "opened", ("opened", result)
    except ModelUnavailable as e:
        return "blocked", ("model", str(e)[:200])
    except Exception as e:  # noqa: BLE001
        return "dropped", ("error", f"{type(e).__name__}: {e}"[:200])
    finally:
        gitutil.cleanup(workdir)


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
        # the verdict is part of the record for every repo we touch, not only drops:
        # ai=ok, no claim rule, and the evidence it was decided on
        _attempt(conn, run_id, name, None, "policy", "pass",
                 f"ai={pol.ai} claim={pol.needs_permission} disclosure={pol.disclosure_required} :: "
                 + " | ".join(pol.reasons)[:400])

        # 2. an issue with no linked PR and no competing claim
        issue = issue_mod.pick(gh, name)
        if not issue:
            return "dropped", ("issue", "no_free_issue")

        # 3. clone, then prove the baseline suite is green before touching anything
        root = os.path.join(workdir, "repo")
        gitutil.clone(name, root)
        sub = verify.project_root(root)
        if sub != root:
            root = sub  # monorepo: test the package that has the build config
        spec = verify.detect(root)
        if not spec:
            return "dropped", ("tests", "no_test_runner_detected")
        baseline = verify.verify(root, spec, workdir=workdir, timeout=config.BASELINE_TIMEOUT)
        if not baseline["ok"]:
            _note_test_failure(conn, name, baseline["reason"])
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
            _note_test_failure(conn, name, f"patched_tests_failed:{code}")
            return "dropped", ("tests", f"patched_tests_failed:{code}")
        test_summary = (f"`{' '.join(spec['test'])}` on the patched tree: "
                        f"{summary['passed']} passed, {summary['failed']} failed "
                        f"(baseline {baseline['summary'].get('passed')} passed)")

        # 6. publish
        result = publish.publish(gh, repo_row, issue, patch, info, test_summary, workdir,
                                 model_id=config.MODEL_ID)
        conn.execute(
            "INSERT INTO prs (repo, number, url, issue_number, branch, title, state, created_at,"
            " last_checked_at, run_id) VALUES (?,?,?,?,?,?,'open',?,?,?)",
            (name, result["pr_number"], result["pr_url"], issue["number"], result["branch"],
             issue["title"], db.now(), db.now(), run_id))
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
        # a previous daily run still marked running is dead: one run at a time
        conn.execute("UPDATE runs SET status='interrupted', finished_at=COALESCE(finished_at, ?)"
                     " WHERE kind='daily' AND status='running'", (db.now(),))
        cur = conn.execute("INSERT INTO runs (kind, started_at, target, status, note) VALUES (?,?,?,?,?)",
                           ("daily", db.now(), target, "running", ""))
        run_id = cur.lastrowid
        conn.commit()
        if not ok:
            conn.execute("UPDATE runs SET status='blocked', finished_at=?, note=? WHERE id=?",
                         (db.now(), f"model unavailable: {reason}", run_id))
            db.event(conn, "run_blocked", f"model unavailable: {reason}")
            log(f"BLOCKED: model unavailable -> {reason}")
            return {"run_id": run_id, "status": "blocked", "reason": reason, "opened": 0}

        rollout = db.kv_get(conn, "rollout", "staged")
        if rollout != "full":
            staged_cap = min(target, config.STAGED_CAP)
            log(f"staged rollout: target {target} capped to {staged_cap} until the first batch is reviewed")
            target = staged_cap
            conn.execute("UPDATE runs SET target=?, note=? WHERE id=?",
                         (target, "staged first batch", run_id))

        used_today = {r["repo"] for r in conn.execute(
            "SELECT DISTINCT repo FROM attempts WHERE at LIKE ? AND outcome='opened'", (today() + "%",))}
        repos = pool.active_repos(conn)
        random.shuffle(repos)
        # repos that can actually yield a PR first, then by pool score
        # a repo that can yield a PR first, then smaller clones before bigger ones:
        # a suite that runs in a minute is what makes five a day possible
        # lane two first: a docs defect needs no suite, so it is what can scale.
        # Repos whose suite has failed before go last, never out.
        repos.sort(key=lambda r: (0 if (r.get("lane") or "code") == "docs" else 1,
                                  0 if (r.get("test_failures") or 0) == 0 else 1,
                                  0 if (r["size_kb"] or 0) < 40000 else 1, -r["score"]))
        opened = dropped = 0
        log(f"daily run {run_id}: target={target} pool={len(repos)} already_used_today={len(used_today)}")

        queue = [r for r in repos
                 if r["full_name"] not in used_today and pool.cooldown_ok(r)]
        state = {"opened": 0, "dropped": 0, "stop": False, "disk_stop": False}
        lock = threading.Lock()

        def worker(slot):
            while True:
                with lock:
                    if state["stop"] or state["opened"] >= target or time.time() > deadline or not queue:
                        return
                    free = free_bytes()
                    if free is not None and free < config.MIN_FREE_BYTES:
                        state["stop"] = True
                        state["disk_stop"] = True
                        log(f"STOP: {free / 1024 ** 3:.2f} GB free, below the "
                            f"{config.MIN_FREE_BYTES / 1024 ** 3:.0f} GB floor; not starting another candidate")
                        return
                    repo_row = queue.pop(0)
                    # a big clone can be most of a gigabyte: skip one that would
                    # take us through the floor rather than stopping the whole run
                    need = (repo_row.get("size_kb") or 0) * 1024 * 2
                    if free is not None and need and free - need < config.MIN_FREE_BYTES:
                        log(f"skip {repo_row['full_name']}: {need / 1024 ** 3:.2f} GB clone, "
                            f"{free / 1024 ** 3:.2f} GB free")
                        continue
                name = repo_row["full_name"]
                attempt_started = time.time()
                payload = {}
                try:
                    with db.connect(db_path) as wconn:
                        if (repo_row.get("lane") or "code") == "docs":
                            outcome, (stage, payload) = _try_docs(wconn, run_id, repo_row, gh, model, dry_run, log)
                        else:
                            outcome, (stage, payload) = _try_repo(wconn, run_id, repo_row, gh, model, dry_run, log)
                        if outcome == "opened":
                            _attempt(wconn, run_id, name, payload.get("issue_number"), "opened", "opened",
                                     "pr_opened", model=config.MODEL_ID, branch=payload["branch"],
                                     pr_number=payload["pr_number"], pr_url=payload["pr_url"],
                                     test_summary=payload.get("test_summary"),
                                     duration_s=round(time.time() - attempt_started, 1))
                        elif outcome == "blocked":
                            _attempt(wconn, run_id, name, None, stage, "error", payload)
                            wconn.execute("UPDATE runs SET status='blocked', note=? WHERE id=?",
                                          (f"model unavailable: {payload}", run_id))
                        else:
                            _attempt(wconn, run_id, name, None, stage, "dropped", payload,
                                     duration_s=round(time.time() - attempt_started, 1))
                except Exception as exc:  # noqa: BLE001
                    msg = f"{type(exc).__name__}: {exc}"
                    if "Resource not accessible by personal access token" in msg or (
                            "HTTP 403" in msg and "/pulls" in msg):
                        # the token cannot open or read PRs on this repo at all:
                        # that is a credential wall, not this candidate's fault
                        outcome, payload = "blocked", ("token", msg[:200])
                    else:
                        outcome, payload = "dropped", msg[:200]
                with lock:
                    if outcome == "opened":
                        state["opened"] += 1
                        used_today.add(name)
                        log(f"opened {state['opened']}/{target}: {name} -> {payload['pr_url']}")
                    elif outcome == "blocked":
                        state["stop"] = True
                        log(f"BLOCKED mid-run: {payload}")
                    else:
                        state["dropped"] += 1

        threads = [threading.Thread(target=worker, args=(i,), daemon=True)
                   for i in range(min(config.MAX_WORKERS, max(1, len(queue))))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        opened, dropped = state["opened"], state["dropped"]

        if rollout != "full" and opened:
            db.kv_set(conn, "staged_batch", f"run {run_id}: {opened} PRs")
            db.event(conn, "staged_batch_ready",
                     f"run {run_id} opened {opened}; review before promoting to {config.DAILY_TARGET}")
            log(f"STAGED: {opened} PRs opened for review; promotion is `prforge.cli promote`")
        if state.get("disk_stop"):
            conn.execute("UPDATE runs SET note=? WHERE id=?",
                         ("stopped early: free space fell below the floor", run_id))
            db.event(conn, "run_disk_stop", f"run {run_id} stopped: free space below the floor")
        status = "ok" if opened >= target else ("partial" if opened else "empty")
        conn.execute("UPDATE runs SET finished_at=?, opened=?, dropped=?, status=? WHERE id=?",
                     (db.now(), opened, dropped, status, run_id))
        db.kv_set(conn, "last_daily_run", db.now())
        log(f"daily run {run_id} finished: opened={opened} dropped={dropped} status={status}")
        return {"run_id": run_id, "status": status, "opened": opened, "dropped": dropped, "target": target}
