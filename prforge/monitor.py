"""Watch every open PR: merges, closes, reviews, CI. Fix change requests automatically."""
import datetime as dt
import os

from . import config, db, fixgen, gitutil, verify
from .github import GitHub, GitHubError
from .model import Model, ModelUnavailable

MAX_FIX_ROUNDS = 2


def _parse(ts):
    try:
        return dt.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")
    except (TypeError, ValueError):
        return None


def _review_state(gh, full_name, number):
    try:
        reviews = gh.reviews(full_name, number)
    except GitHubError:
        return "unknown", []
    latest = {}
    for r in reviews:
        who = (r.get("user") or {}).get("login", "")
        if r.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            latest[who] = r
    state = "none"
    comments = []
    for who, r in latest.items():
        if r["state"] == "CHANGES_REQUESTED":
            state = "changes_requested"
            comments.append({"who": who, "body": (r.get("body") or "")[:1500]})
        elif r["state"] == "APPROVED" and state == "none":
            state = "approved"
    try:
        for c in gh.review_comments(full_name, number)[-15:]:
            comments.append({"who": (c.get("user") or {}).get("login", ""),
                             "path": c.get("path", ""), "body": (c.get("body") or "")[:1200]})
    except GitHubError:
        pass
    return state, comments


def _close_reason(gh, full_name, number):
    try:
        comments = gh.issue_comments(full_name, number)
    except GitHubError:
        return ""
    for c in reversed(comments):
        body = (c.get("body") or "").strip()
        if body:
            return f"{(c.get('user') or {}).get('login','')}: {body[:300]}"
    return ""


def auto_fix(gh, model, pr_row, comments, ci_note, log=print):
    """Push a follow-up commit that answers the review or the failing checks."""
    full_name = pr_row["repo"]
    branch = pr_row["branch"]
    workdir = os.path.join(config.DATA, "clones", f"fix-{full_name.replace('/', '__')}-{pr_row['number']}")
    root = os.path.join(workdir, "repo")
    try:
        gitutil.clone(full_name, root)
        gitutil.git(["fetch", f"https://github.com/{gh.login}/{full_name.split('/')[1]}.git",
                     f"{branch}:{branch}"], cwd=root, token=config.GITHUB_TOKEN)
        gitutil.git(["checkout", branch], cwd=root)
        spec = verify.detect(root)
        if not spec:
            return False, "no_test_runner_detected"
        issue = {"number": pr_row["issue_number"], "title": pr_row["title"], "body": "", "labels": []}
        feedback = "Reviewer feedback:\n" + "\n".join(
            f"- {c.get('who','?')} on {c.get('path','(general)')}: {c.get('body','')}" for c in comments[:10])
        if ci_note:
            feedback += f"\n\nFailing checks:\n{ci_note[:3000]}"
        feedback += ("\n\nProduce a diff that applies on top of the CURRENT branch head "
                     "(it already contains the first version of the fix).")
        patch, info = fixgen.generate(model, root, issue, feedback=feedback)
        if not patch:
            return False, info.get("reason", "no_patch")
        ok, err = gitutil.apply_patch(root, patch)
        if not ok:
            return False, f"apply_failed:{err[:200]}"
        code, out = verify.run(root, spec)
        if code != 0:
            return False, f"tests_failed_after_fix:{code}"
        sha = gitutil.commit(root, "Address review feedback\n")
        gitutil.push(root, f"https://github.com/{gh.login}/{full_name.split('/')[1]}.git", branch)
        return True, sha
    finally:
        gitutil.cleanup(workdir)


def run_monitor(log=print, gh=None, model=None, db_path=None, fix=True):
    gh = gh or GitHub()
    model = model or Model()
    results = {"checked": 0, "merged": 0, "closed": 0, "fixed": 0, "stuck": 0, "errors": 0}
    with db.connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM prs WHERE state='open' ORDER BY created_at")]
        for row in rows:
            full_name, number = row["repo"], row["number"]
            try:
                pr = gh.pull(full_name, number)
            except GitHubError as e:
                results["errors"] += 1
                log(f"cannot read {full_name}#{number}: {e}")
                continue
            results["checked"] += 1
            now = db.now()
            if pr.get("merged_at") or pr.get("state") == "closed" and pr.get("merged"):
                conn.execute("UPDATE prs SET state='merged', merged_at=?, last_checked_at=? WHERE repo=? AND number=?",
                             (pr["merged_at"], now, full_name, number))
                conn.execute("UPDATE repos SET prs_merged=prs_merged+1 WHERE full_name=?", (full_name,))
                try:
                    gh.delete_branch(f"{gh.login}/{full_name.split('/')[1]}", row["branch"])
                except GitHubError:
                    pass
                db.event(conn, "pr_merged", row["url"], full_name)
                results["merged"] += 1
                log(f"merged: {row['url']}")
                continue
            if pr.get("state") == "closed":
                reason = _close_reason(gh, full_name, number)
                conn.execute("UPDATE prs SET state='closed', closed_at=?, close_reason=?, last_checked_at=?"
                             " WHERE repo=? AND number=?", (pr.get("closed_at"), reason[:400], now, full_name, number))
                conn.execute("UPDATE repos SET prs_closed=prs_closed+1 WHERE full_name=?", (full_name,))
                db.event(conn, "pr_closed", reason[:200], full_name)
                results["closed"] += 1
                continue

            created = _parse(row["created_at"])
            stuck = round((dt.datetime.now() - created).days, 1) if created else 0.0
            rstate, comments = _review_state(gh, full_name, number)
            ci = gh.checks(full_name, pr["head"]["sha"])
            green = ci["state"] in ("success", "neutral", "skipped")
            failing = [r for r in ci["runs"] if r.get("conclusion") in ("failure", "timed_out", "cancelled")]
            ci_note = "\n".join(f"- {r['name']}: {r.get('output','')[:500]}" for r in failing[:5])
            conn.execute(
                "UPDATE prs SET review_state=?, needs_change=?, ci_state=?, green=?, last_checked_at=?, stuck_days=?"
                " WHERE repo=? AND number=?",
                (rstate, 1 if rstate == "changes_requested" else 0, ci["state"], 1 if green else 0,
                 now, stuck, full_name, number))
            if stuck >= 7:
                results["stuck"] += 1
            # pending CI is not a reason to touch the branch: only a finished
            # failing check, or a reviewer asking for a change, is
            needs_work = (rstate == "changes_requested") or bool(failing)
            if needs_work and fix and row["fix_rounds"] < MAX_FIX_ROUNDS:
                ok, note = auto_fix(gh, model, row, comments, ci_note, log=log)
                if ok:
                    conn.execute("UPDATE prs SET fix_rounds=fix_rounds+1 WHERE repo=? AND number=?",
                                 (full_name, number))
                    db.event(conn, "pr_autofix", f"pushed {note}", full_name)
                    results["fixed"] += 1
                    log(f"auto-fix pushed for {full_name}#{number}")
                else:
                    db.event(conn, "pr_autofix_failed", str(note)[:200], full_name)
                    log(f"auto-fix failed for {full_name}#{number}: {note}")
        conn.execute("UPDATE repos SET prs_stuck=(SELECT count(*) FROM prs p WHERE p.repo=repos.full_name"
                     " AND p.state='open' AND p.stuck_days>=7)")
    log(f"monitor: {results}")
    return results
