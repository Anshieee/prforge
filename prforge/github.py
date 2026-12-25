"""Thin GitHub REST client: token auth, retries, rate-limit awareness."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config


class GitHubError(Exception):
    def __init__(self, status, message, path=""):
        super().__init__(f"HTTP {status} on {path}: {message}")
        self.status = status
        self.path = path


class GitHub:
    def __init__(self, token=None, api=None, login=None, sleep=time.sleep):
        self.token = token or config.GITHUB_TOKEN
        self.api = api or config.GITHUB_API
        self.login = login or config.GITHUB_LOGIN
        self._sleep = sleep
        self.calls = 0

    # -- low level -------------------------------------------------------
    def request(self, method, path, body=None, accept="application/vnd.github+json", retries=3, raw=False):
        url = path if path.startswith("http") else self.api + path
        data = json.dumps(body).encode() if body is not None else None
        headers = {
            "Authorization": "Bearer " + self.token,
            "Accept": accept,
            "User-Agent": "ansh-prforge",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if data:
            headers["Content-Type"] = "application/json"
        last = None
        for attempt in range(retries):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    self.calls += 1
                    payload = r.read().decode("utf-8", "replace")
                    self._respect_limits(r.headers)
                    if raw:
                        return payload
                    if not payload.strip():
                        return {}
                    try:
                        return json.loads(payload)
                    except ValueError:
                        return {"_raw": payload}
            except urllib.error.HTTPError as e:
                self.calls += 1
                raw = e.read().decode("utf-8", "replace")
                if e.code in (403, 429) and ("rate limit" in raw.lower() or e.headers.get("x-ratelimit-remaining") == "0"):
                    wait = self._wait_seconds(e.headers)
                    last = GitHubError(e.code, "rate limited", path)
                    self._sleep(min(wait, 120))
                    continue
                if e.code in (500, 502, 503, 504):
                    last = GitHubError(e.code, raw[:200], path)
                    self._sleep(2 + attempt * 3)
                    continue
                raise GitHubError(e.code, raw[:400], path)
            except urllib.error.URLError as e:
                last = GitHubError(0, str(e), path)
                self._sleep(2 + attempt * 3)
        raise last or GitHubError(0, "request failed", path)

    def _wait_seconds(self, headers):
        reset = headers.get("x-ratelimit-reset")
        if reset:
            try:
                return max(1, int(reset) - int(time.time()) + 2)
            except ValueError:
                pass
        return 60

    def _respect_limits(self, headers):
        remaining = headers.get("x-ratelimit-remaining")
        if remaining is not None and remaining.isdigit() and int(remaining) < 5:
            self._sleep(self._wait_seconds(headers))

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, body, **kw):
        return self.request("POST", path, body, **kw)

    def patch(self, path, body, **kw):
        return self.request("PATCH", path, body, **kw)

    def put(self, path, body, **kw):
        return self.request("PUT", path, body, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    # -- search ----------------------------------------------------------
    def search_issues(self, query, per_page=100, max_pages=10, sort="updated", order="desc"):
        out = []
        for page in range(1, max_pages + 1):
            q = urllib.parse.quote(query)
            data = self.get(f"/search/issues?q={q}&per_page={per_page}&page={page}&sort={sort}&order={order}")
            items = data.get("items", [])
            out.extend(items)
            if len(items) < per_page or len(out) >= min(data.get("total_count", 0), per_page * max_pages):
                break
            self._sleep(2)  # search API is 30/min
        return out

    # -- repo helpers ----------------------------------------------------
    def repo(self, full_name):
        return self.get(f"/repos/{full_name}")

    def raw_file(self, full_name, path, ref=None):
        q = f"?ref={urllib.parse.quote(ref)}" if ref else ""
        try:
            return self.request(
                "GET", f"/repos/{full_name}/contents/{urllib.parse.quote(path)}{q}",
                accept="application/vnd.github.raw", raw=True,
            )
        except GitHubError as e:
            if e.status == 404:
                return None
            raise

    def issues(self, full_name, labels=None, state="open", per_page=100, max_pages=2):
        out = []
        for page in range(1, max_pages + 1):
            params = {"state": state, "per_page": per_page, "page": page, "sort": "created", "direction": "desc"}
            if labels:
                params["labels"] = ",".join(labels)
            q = urllib.parse.urlencode(params)
            items = self.get(f"/repos/{full_name}/issues?{q}")
            out.extend(items)
            if len(items) < per_page:
                break
        return out

    def issue_timeline(self, full_name, number):
        return self.get(f"/repos/{full_name}/issues/{number}/timeline?per_page=100")

    def issue_comments(self, full_name, number):
        return self.get(f"/repos/{full_name}/issues/{number}/comments?per_page=100")

    def pulls(self, full_name, state="all", per_page=100, max_pages=2, sort="updated"):
        out = []
        for page in range(1, max_pages + 1):
            q = urllib.parse.urlencode({"state": state, "per_page": per_page, "page": page, "sort": sort, "direction": "desc"})
            items = self.get(f"/repos/{full_name}/pulls?{q}")
            out.extend(items)
            if len(items) < per_page:
                break
        return out

    def pull(self, full_name, number):
        return self.get(f"/repos/{full_name}/pulls/{number}")

    def reviews(self, full_name, number):
        return self.get(f"/repos/{full_name}/pulls/{number}/reviews?per_page=100")

    def review_comments(self, full_name, number):
        return self.get(f"/repos/{full_name}/pulls/{number}/comments?per_page=100")

    def checks(self, full_name, ref):
        data = self.get(f"/repos/{full_name}/commits/{ref}/check-runs?per_page=100",
                        accept="application/vnd.github+json")
        runs = data.get("check_runs", [])
        if not runs:
            st = self.get(f"/repos/{full_name}/commits/{ref}/status")
            return {"state": st.get("state", "unknown"), "runs": []}
        worst = "success"
        order = {"success": 0, "neutral": 1, "skipped": 1, "unknown": 2, "queued": 3, "in_progress": 3,
                 "action_required": 4, "failure": 5, "timed_out": 5, "cancelled": 5}
        for r in runs:
            if r.get("status") != "completed":
                state = "pending"
            else:
                state = r.get("conclusion") or "unknown"
            if order.get(state, 2) > order.get(worst, 0):
                worst = state
        return {"state": worst, "runs": [{"name": r.get("name"), "conclusion": r.get("conclusion"),
                                          "status": r.get("status"), "id": r.get("id"),
                                          "output": ((r.get("output") or {}).get("summary") or "")[:2000]}
                                         for r in runs]}

    def create_fork(self, full_name):
        owner, name = full_name.split("/")
        try:
            return self.post(f"/repos/{owner}/{name}/forks", {})
        except GitHubError as e:
            if e.status == 422:  # fork already exists
                return self.get(f"/repos/{self.login}/{name}")
            raise

    def create_pull(self, full_name, head, base, title, body, draft=False):
        return self.post(f"/repos/{full_name}/pulls",
                         {"title": title, "body": body, "head": head, "base": base, "draft": draft})

    def delete_branch(self, full_name, branch):
        return self.delete(f"/repos/{full_name}/git/refs/heads/{branch}")


def open_pr_repos(gh, login):
    """Repos where the account already has an open PR (skip them)."""
    items = gh.search_issues(f"is:pr is:open author:{login}", per_page=100, max_pages=3)
    repos = set()
    for it in items:
        url = it.get("repository_url", "")
        if "/repos/" in url:
            repos.add(url.split("/repos/", 1)[1])
    return repos
