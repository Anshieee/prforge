"""The repository pool: dynamic, evidence-based, self-pruning.

A repo earns its place by evidence that it merged pull requests from outside
contributors recently. It loses it when that evidence stops.
"""
import datetime as dt
import json
import math
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import config, db, policy, verify
from .github import GitHubError

OUTSIDE_ASSOC = {"CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE"}

# A PR from a bot is not evidence that a project welcomes outside humans.
BOT_LOGINS = {
    "dependabot", "dependabot-preview", "renovate", "renovate-bot", "github-actions",
    "pre-commit-ci", "codecov", "mergify", "allcontributors", "snyk-bot", "greenkeeper",
    "depfu", "imgbot", "lgtm-com", "restyled-io", "whitesource-bolt", "step-security-bot",
    "pyup-bot", "mend-bolt-for-github", "dependabot[bot]", "renovate[bot]",
}


def is_bot(item):
    user = item.get("user") or {}
    login = (user.get("login") or "").lower()
    if user.get("type") == "Bot":
        return True
    if login.endswith("[bot]") or login.endswith("-bot") or login.endswith("_bot"):
        return True
    return login in BOT_LOGINS


def supported_languages():
    return verify.supported_languages()
ISSUE_LABELS = ["good first issue", "documentation", "help wanted", "bug", "beginner"]
GOOD_LABEL_SET = {"good first issue", "documentation", "help wanted", "bug", "beginner", "easy", "docs"}
POOL_POLICY_PATHS = ["CONTRIBUTING.md", ".github/CONTRIBUTING.md", "README.md",
                     "AI_POLICY.md", ".github/AI_POLICY.md"]


def _iso(days_ago):
    return (dt.date.today() - dt.timedelta(days=days_ago)).isoformat()


def merged_prs_by_repo(gh, days=10, max_pages=10):
    """Aggregate recently merged PRs by repo, separating outside contributions."""
    query = f"is:pr is:merged merged:>={_iso(days)}"
    items = gh.search_issues(query, per_page=100, max_pages=max_pages, sort="updated")
    return _aggregate(items)


def _aggregate(items):
    agg = {}
    for it in items:
        repo_url = it.get("repository_url", "")
        if "/repos/" not in repo_url:
            continue
        name = repo_url.split("/repos/", 1)[1]
        if is_bot(it):
            continue
        row = agg.setdefault(name, {"outside": 0, "total": 0, "authors": {}, "first_timers": 0})
        row["total"] += 1
        if it.get("author_association") in OUTSIDE_ASSOC:
            row["outside"] += 1
            login = (it.get("user") or {}).get("login", "")
            row["authors"][login] = row["authors"].get(login, 0) + 1
            if it.get("author_association") == "FIRST_TIME_CONTRIBUTOR":
                row["first_timers"] += 1
    return agg


def merged_prs_windowed(gh, days=30, windows=3, max_pages=10, log=print):
    """Merged PRs over a longer period, in windows, because one search caps at 1000."""
    agg = {}
    span = max(1, days // windows)
    for i in range(windows):
        until = days - i * span
        since = max(0, until - span)
        query = f"is:pr is:merged merged:{_iso(until)}..{_iso(since)}"
        items = gh.search_issues(query, per_page=100, max_pages=max_pages, sort="updated")
        part = _aggregate(items)
        for name, row in part.items():
            cur = agg.setdefault(name, {"outside": 0, "total": 0})
            cur["outside"] += row["outside"]
            cur["total"] += row["total"]
        log(f"window {since}d..{until}d: {len(items)} merged PRs, {len(part)} repos")
    return agg


def repo_search(gh, languages=("python", "javascript", "typescript"), min_stars=50,
                pushed_days=14, pages=3, log=print):
    """Second source: active repos in languages whose tests we can actually run."""
    out = {}
    for lang in languages:
        for page in range(1, pages + 1):
            q = urllib.parse.quote(f"language:{lang} stars:>={min_stars} archived:false pushed:>={_iso(pushed_days)}")
            try:
                data = gh.get(f"/search/repositories?q={q}&per_page=100&page={page}&sort=updated")
            except GitHubError as e:
                log(f"repo search {lang} p{page} failed: {e}")
                break
            items = data.get("items", [])
            for it in items:
                out[it["full_name"]] = {"outside": None, "total": None}
            if len(items) < 100:
                break
            gh._sleep(2.1)
        log(f"repo search {lang}: {len(out)} candidates so far")
    return out


def verify_health(gh, full_name, days=30, sleep=2.1, log=print):
    """One search call: how many of this repo's recent merges came from outside?"""
    try:
        items = gh.search_issues(f"repo:{full_name} is:pr is:merged merged:>={_iso(days)}",
                                 per_page=100, max_pages=1)
    except GitHubError:
        return {"outside": 0, "total": 0}
    humans = [it for it in items if not is_bot(it)]
    authors = {}
    first = 0
    for it in humans:
        if it.get("author_association") in OUTSIDE_ASSOC:
            login = (it.get("user") or {}).get("login", "")
            authors[login] = authors.get(login, 0) + 1
            if it.get("author_association") == "FIRST_TIME_CONTRIBUTOR":
                first += 1
    gh._sleep(sleep)
    return {"outside": sum(authors.values()), "total": len(humans),
            "authors": authors, "first_timers": first}


def diversity(counts):
    """Distinct outside authors, and how much one person dominates the merges."""
    authors = counts.get("authors") or {}
    n = len(authors)
    top = max(authors.values()) if authors else 0
    share = top / counts["outside"] if counts.get("outside") else 1.0
    return n, share, counts.get("first_timers", 0)


def admits_newcomers(counts, min_authors=6, max_top_share=0.5):
    """A repo is open to strangers if many different people land PRs there, or a
    few do and at least one of them was a first-time contributor.

    Three named people doing 98 of 100 merges is a small team using PRs, not
    evidence that a stranger's patch will be reviewed.
    """
    n, share, first = diversity(counts)
    if counts.get("outside", 0) < 3 or share > max_top_share:
        return False
    return n >= min_authors or (n >= 3 and first >= 1)


def _score(outside, total, good_issues, has_ci, stars, size_kb=0):
    rate = outside / total if total else 0.0
    size_penalty = 0
    if size_kb > 300000:
        size_penalty = 12
    elif size_kb > 100000:
        size_penalty = 6
    elif size_kb > 40000:
        size_penalty = 2
    return round(
        40 * min(rate, 1.0)
        + 8 * min(outside, 10)
        + 2 * min(good_issues, 15)
        + (5 if has_ci else 0)
        + (2 if stars and stars > 200 else 0)
        - (3 if stars and stars > 60000 else 0)  # giant repos: slow CI, pickier review
        - size_penalty,
        2)


def assess(gh, full_name, counts):
    """Full check of one candidate repo. Returns a row dict or a drop dict."""
    owner, name = full_name.split("/", 1)
    try:
        meta = gh.repo(full_name)
    except GitHubError as e:
        return {"full_name": full_name, "status": "dropped", "drop_reason": f"meta:{e.status}"}
    if meta.get("archived") or meta.get("disabled"):
        return {"full_name": full_name, "status": "dropped", "drop_reason": "archived"}
    if meta.get("fork"):
        return {"full_name": full_name, "status": "dropped", "drop_reason": "fork"}
    if owner.lower() == config.GITHUB_LOGIN.lower():
        return {"full_name": full_name, "status": "dropped", "drop_reason": "own_repo"}
    language = meta.get("language") or ""
    if language not in supported_languages():
        return {"full_name": full_name, "status": "dropped", "drop_reason": f"language:{language or 'none'}"}
    stars = meta.get("stargazers_count", 0)
    if stars is not None and stars < 30:
        return {"full_name": full_name, "status": "dropped", "drop_reason": f"stars:{stars}"}

    texts = {}
    for path in POOL_POLICY_PATHS:
        try:
            body = gh.raw_file(full_name, path)
        except GitHubError:
            body = None
        if isinstance(body, str) and body:
            texts[path] = body
    pol = policy.analyze(texts)
    if pol.ai != "ok":
        return {"full_name": full_name, "status": "dropped", "drop_reason": f"ai_policy:{pol.ai}",
                "ai_policy": pol.ai}
    if pol.needs_permission:
        return {"full_name": full_name, "status": "dropped", "drop_reason": "claim_required",
                "ai_policy": pol.ai}

    try:
        root_listing = gh.get(f"/repos/{full_name}/contents/")
    except GitHubError:
        root_listing = []
    verifiable, why = verify.verifiable_from_listing(root_listing)
    names = {e.get("name", "").lower() for e in root_listing if isinstance(e, dict)}
    has_docs = any(n.startswith("readme") for n in names) or "docs" in names or "doc" in names
    if not verifiable and not has_docs:
        return {"full_name": full_name, "status": "dropped",
                "drop_reason": f"not_verifiable:{why}_and_no_docs"}
    lane = "code" if verifiable else "docs"

    has_ci = 0
    try:
        workflows = gh.get(f"/repos/{full_name}/contents/.github/workflows")
        has_ci = 1 if isinstance(workflows, list) and workflows else 0
    except GitHubError:
        has_ci = 0

    try:
        issues = gh.issues(full_name, labels=None, max_pages=1)
    except GitHubError:
        issues = []
    good = [i for i in issues
            if "pull_request" not in i and not i.get("assignees")
            and any((l.get("name") or "").lower() in GOOD_LABEL_SET for l in i.get("labels", []))]
    outside, total = counts["outside"], counts["total"]
    n_authors, top_share, first_timers = diversity(counts)
    if outside < 2:
        return {"full_name": full_name, "status": "dropped", "drop_reason": f"too_few_outside_merges:{outside}"}
    if not admits_newcomers(counts):
        return {"full_name": full_name, "status": "dropped",
                "drop_reason": f"narrow_outside_set:{n_authors}authors/{top_share:.0%}top"}
    return {
        "full_name": full_name,
        "language": language,
        "stars": stars,
        "size_kb": meta.get("size") or 0,
        "default_branch": meta.get("default_branch") or "main",
        "outside_merged": outside,
        "total_merged": total,
        "outside_rate": round(outside / total, 3) if total else 0.0,
        "outside_authors": n_authors,
        "top_author_share": round(top_share, 2),
        "first_timers": first_timers,
        "open_good_issues": len(good),
        "ai_policy": pol.ai,
        "needs_permission": 1 if pol.needs_permission else 0,
        "has_ci": has_ci,
        "lane": lane,
        "docs_ok": 1 if has_docs else 0,
        "score": _score(outside, total, len(good), has_ci, stars, meta.get("size") or 0),
        "status": "active",
        "drop_reason": None,
    }


def upsert_repo(conn, row):
    existing = conn.execute("SELECT full_name FROM repos WHERE full_name=?", (row["full_name"],)).fetchone()
    ts = db.now()
    if existing:
        fields = {k: v for k, v in row.items() if k != "full_name"}
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE repos SET {sets}, checked_at=? WHERE full_name=?",
                     list(fields.values()) + [ts, row["full_name"]])
    else:
        row = dict(row)
        row["added_at"] = ts
        row["checked_at"] = ts
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        conn.execute(f"INSERT INTO repos ({cols}) VALUES ({marks})", list(row.values()))


def refresh(gh, days=30, limit=None, workers=8, log=print, budget=260):
    """Rebuild the pool. Adds new repos, re-checks known ones, drops the dead.

    budget: how many per-repo health searches the second source may spend.
    """
    config.ensure_dirs()
    with db.connect() as conn:
        db.kv_set(conn, "pool_refresh_started", db.now())
    agg = merged_prs_windowed(gh, days=days, windows=3, log=log)
    log(f"discovery: {len(agg)} repos with merged PRs in the last {days} days")

    with db.connect() as conn:
        known = {r["full_name"]: dict(r) for r in conn.execute("SELECT * FROM repos")}
        # only policy/structure drops are permanent; transient errors get another look
        # not permanent: transient errors, and drops that were only about our own
        # environment (a language whose toolchain was missing at the time)
        # not permanent: transient errors, drops that were only about our own
        # environment, and repos that failed the old suite-only rule but can
        # still carry a mechanically verified docs fix
        blocked = {r["full_name"] for r in conn.execute(
            "SELECT full_name FROM repos WHERE status='dropped'"
            " AND drop_reason NOT LIKE 'error:%' AND drop_reason NOT LIKE 'language:%'"
            " AND drop_reason NOT LIKE 'not_verifiable%'")}

    already_open = set()
    try:
        from .github import open_pr_repos
        already_open = open_pr_repos(gh, gh.login)
        log(f"repos with an open PR from {gh.login}: {len(already_open)}")
    except GitHubError as e:
        log(f"warning: could not list open PRs ({e})")

    candidates = {}
    for name, counts in agg.items():
        if name in blocked or name in already_open or counts["outside"] < 1:
            continue
        candidates[name] = counts

    # second source: active repos in languages we can test, verified one by one
    if len(candidates) < config.POOL_TARGET_SIZE:
        extra = repo_search(gh, log=log)
        need = max(0, config.POOL_TARGET_SIZE * 2 - len(candidates))
        spent = 0
        for name in extra:
            if spent >= min(budget, need):
                break
            if name in candidates or name in blocked or name in already_open:
                continue
            spent += 1
            counts = verify_health(gh, name, days=days)
            if counts["outside"] >= 1:
                candidates[name] = counts
            if spent % 40 == 0:
                log(f"verified {spent} second-source repos, {len(candidates)} candidates")
        log(f"second source added {len(candidates)} candidates total")

    ranked = sorted(candidates.items(), key=lambda kv: -kv[1]["outside"])
    if limit:
        ranked = ranked[:limit]
    log(f"candidates after cheap filters: {len(ranked)}")

    fresh = []
    checked = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(assess, gh, name, counts): name for name, counts in ranked}
        for fut in as_completed(futs):
            name = futs[fut]
            try:
                row = fut.result()
            except Exception as e:  # one bad repo must not stop the refresh
                row = {"full_name": name, "status": "dropped", "drop_reason": f"error:{type(e).__name__}"}
            checked += 1
            fresh.append(row)
            if checked % 25 == 0:
                log(f"checked {checked}/{len(ranked)}")

    with db.connect() as conn:
        added = kept = dropped = 0
        for row in fresh:
            before = known.get(row["full_name"])
            upsert_repo(conn, row)
            if row["status"] == "dropped":
                dropped += 1
                if not before or before["status"] != "dropped":
                    db.event(conn, "repo_dropped", row["drop_reason"], row["full_name"])
            elif before:
                kept += 1
            else:
                added += 1
                db.event(conn, "repo_added", f"score={row['score']} outside={row['outside_merged']}",
                         row["full_name"])
        active = conn.execute("SELECT count(*) c FROM repos WHERE status='active'").fetchone()["c"]
        db.kv_set(conn, "pool_last_refresh", db.now())
        db.kv_set(conn, "pool_size", active)
        log(f"pool: {active} active ({added} added, {kept} kept, {dropped} dropped)")
        return {"active": active, "added": added, "kept": kept, "dropped": dropped,
                "checked": len(fresh), "candidates": len(ranked)}


def active_repos(conn, min_score=0.0):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM repos WHERE status='active' AND score>=? ORDER BY score DESC", (min_score,))]


def cooldown_ok(repo_row, cooldown_days=None):
    cooldown_days = cooldown_days or config.MAX_PER_REPO_COOLDOWN_DAYS
    last = repo_row.get("last_used_at")
    if not last:
        return True
    try:
        then = dt.datetime.strptime(last[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return True
    return (dt.datetime.now() - then).days >= cooldown_days
