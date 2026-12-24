"""Choosing an issue that can plausibly become a small, tested fix."""
import re

from .github import GitHubError

GOOD_LABELS = ["good first issue", "documentation", "help wanted", "bug", "beginner", "easy"]
BAD_LABEL_WORDS = ["rfc", "design", "discussion", "proposal", "needs-triage", "epic",
                   "question", "wontfix", "blocked", "help wanted : design"]
CLAIM_PATTERNS = [
    r"\bi(?:'m| am) (?:working|on it)\b", r"\bworking on (?:this|it)\b", r"\bcan i (?:take|work on)\b",
    r"\bassign (?:me|this to me)\b", r"\bi(?:'ll| will) take\b", r"\bplease assign\b",
    r"\bclaimed\b", r"\bdibs\b", r"\bopened (?:a )?(?:pr|pull request)\b",
]
MIN_BODY = 60


def _label_names(issue):
    return [l.get("name", "") for l in issue.get("labels", [])]


def label_score(labels):
    low = " ".join(labels).lower()
    score = 0
    if "good first issue" in low:
        score += 6
    if "documentation" in low or "docs" in low:
        score += 4
    if "bug" in low:
        score += 3
    if "help wanted" in low:
        score += 1
    if any(w in low for w in BAD_LABEL_WORDS):
        score -= 8
    return score


def prefilter(issue, now_ts=None):
    """Cheap local filters. Returns (ok, reason)."""
    if issue.get("pull_request"):
        return False, "is_pr"
    if issue.get("assignees"):
        return False, "assigned"
    body = issue.get("body") or ""
    if len(body.strip()) < MIN_BODY:
        return False, "body_too_short"
    labels = _label_names(issue)
    low = " ".join(labels).lower()
    if any(w in low for w in BAD_LABEL_WORDS):
        return False, f"label:{low[:40]}"
    if re.search(r"\b(rfc|proposal|design doc|discussion)\b", (issue.get("title") or "").lower()):
        return False, "title_design"
    return True, "ok"


def has_linked_pr(gh, full_name, number):
    try:
        timeline = gh.issue_timeline(full_name, number)
    except GitHubError:
        return True  # cannot verify -> fail closed
    for ev in timeline:
        if ev.get("event") in ("cross-referenced", "connected", "closed"):
            src = (ev.get("source") or {}).get("issue") or {}
            if src.get("pull_request"):
                return True
    return False


def is_claimed(gh, full_name, number):
    try:
        comments = gh.issue_comments(full_name, number)
    except GitHubError:
        return True  # cannot verify -> fail closed
    for c in comments[-15:]:
        body = (c.get("body") or "").lower()
        for pat in CLAIM_PATTERNS:
            if re.search(pat, body):
                return True
    return False


def candidates(gh, full_name, limit=25):
    """Open issues that pass local filters, best first.

    The REST issues API ANDs comma-separated labels, so asking for five labels
    returns almost nothing. Fetch once and filter labels locally instead.
    """
    try:
        issues = gh.issues(full_name, labels=None, max_pages=2)
    except GitHubError:
        return []
    wanted = {l.lower() for l in GOOD_LABELS}
    out = []
    for issue in issues:
        names = [n.lower() for n in _label_names(issue)]
        if not any(n in wanted for n in names):
            continue
        ok, reason = prefilter(issue)
        if not ok:
            continue
        labels = _label_names(issue)
        out.append({
            "number": issue["number"],
            "title": issue.get("title") or "",
            "url": issue.get("html_url") or "",
            "labels": labels,
            "author": (issue.get("user") or {}).get("login", ""),
            "created_at": issue.get("created_at"),
            "updated_at": issue.get("updated_at"),
            "body": issue.get("body") or "",
            "body_chars": len(issue.get("body") or ""),
            "score": label_score(labels) + min(len(issue.get("body") or "") / 2000.0, 2),
        })
    out.sort(key=lambda i: -i["score"])
    return out[:limit]


def pick(gh, full_name, exclude=()):
    """Best issue with no linked PR and no competing claim. Returns dict or None."""
    for cand in candidates(gh, full_name):
        if cand["number"] in exclude:
            continue
        if has_linked_pr(gh, full_name, cand["number"]):
            continue
        if is_claimed(gh, full_name, cand["number"]):
            continue
        return cand
    return None
