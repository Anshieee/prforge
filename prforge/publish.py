"""Opening the pull request: fork, branch, commit, push, PR body."""
import os
import re

from . import config, gitutil

DISCLOSURE = ("_Disclosure: this patch was drafted with an AI assistant ({model}) and only opened after "
              "the repository's own test suite passed on the patched tree. Happy to adjust anything._")


def branch_name(issue_number, title):
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")[:40] or "fix"
    return f"prforge/{issue_number}-{slug}"


def pr_body(issue, patch_info, test_summary, model_id):
    files = patch_info.get("diff", {}).get("files", [])
    lines = [
        f"Fixes #{issue['number']}",
        "",
        f"### What this changes",
        f"{issue['title'].strip().rstrip('.')}.",
        "",
        "Touched files:",
    ]
    lines += [f"- `{f}`" for f in files[:10]]
    lines += ["", "### Testing", test_summary or "repository test suite", ""]
    lines += [DISCLOSURE.format(model=model_id), ""]
    return "\n".join(lines)


def docs_pr_body(defect, check_evidence, model_id):
    lines = [
        "### What this fixes",
        f"`{defect.path}` line {defect.line}: {defect.evidence}",
        "",
        "### How it was checked",
        f"Mechanically, not by eye: {check_evidence}.",
        "",
        f"_Disclosure: this patch was drafted with an AI assistant ({model_id}) and only opened after a "
        f"mechanical check on the specific defect passed. It changes this one line and nothing else._",
        "",
    ]
    return "\n".join(lines)


def _unique(branch, root):
    """A branch name that cannot collide with an earlier attempt on the fork."""
    try:
        sha = gitutil.head_sha(root)[:7]
    except Exception:
        sha = "x"
    return f"{branch}-{sha}"


def docs_title(defect):
    if defect.kind == "dead_link":
        return f"docs: fix a dead link in {defect.path}"
    if defect.kind == "dead_rel_link":
        return f"docs: fix a link to a file that does not exist in {defect.path}"
    if defect.kind == "bad_anchor":
        return f"docs: fix an anchor that matches no heading in {defect.path}"
    if defect.kind == "missing_flag":
        return f"docs: {defect.token} is documented but does not exist"
    if defect.kind == "missing_path":
        return f"docs: fix a path that does not exist in {defect.path}"
    return f"docs: fix {defect.kind} in {defect.path}"


def ensure_fork(gh, full_name):
    login = gh.login
    name = full_name.split("/")[1]
    try:
        repo = gh.get(f"/repos/{login}/{name}")
        if repo.get("fork") and (repo.get("parent") or {}).get("full_name") == full_name:
            return f"{login}/{name}"
    except Exception:
        pass
    fork = gh.create_fork(full_name)
    return fork.get("full_name") or f"{login}/{name}"


def publish_docs(gh, repo_row, defect, patch, check_evidence, workdir, model_id=None):
    """A docs PR: one defect, one file, a mechanical check that it is gone."""
    full_name = repo_row["full_name"]
    slug = re.sub(r"[^a-z0-9]+", "-", f"{defect.kind}-{defect.path}".lower()).strip("-")[:50]
    branch = f"prforge/docs-{slug}"
    fork = ensure_fork(gh, full_name)
    root = os.path.join(workdir, "repo")
    gitutil.clone(full_name, root, depth=1)
    branch = _unique(branch, root)
    gitutil.create_branch(root, branch)
    ok, err = gitutil.apply_patch(root, patch)
    if not ok:
        raise gitutil.GitError(f"patch did not apply at publish time: {err}")
    sha = gitutil.commit(root, f"docs: {defect.evidence[:120]}\n", paths=[defect.path])
    gitutil.push(root, f"https://github.com/{fork}.git", branch)
    pr = gh.create_pull(full_name, head=f"{gh.login}:{branch}",
                        base=repo_row.get("default_branch") or "main",
                        title=docs_title(defect),
                        body=docs_pr_body(defect, check_evidence, model_id or config.MODEL_ID))
    return {"pr_number": pr["number"], "pr_url": pr["html_url"], "branch": branch, "sha": sha, "fork": fork}


def publish(gh, repo_row, issue, patch, patch_info, test_summary, workdir, model_id=None):
    """Returns dict(pr_number, pr_url, branch, sha). Raises on failure."""
    full_name = repo_row["full_name"]
    branch = branch_name(issue["number"], issue["title"])
    fork = ensure_fork(gh, full_name)
    root = os.path.join(workdir, "repo")
    gitutil.clone(full_name, root, depth=1)
    branch = _unique(branch, root)
    gitutil.create_branch(root, branch)
    ok, err = gitutil.apply_patch(root, patch)
    if not ok:
        raise gitutil.GitError(f"patch did not apply at publish time: {err}")
    message = f"{issue['title'].strip()}\n\nFixes #{issue['number']}\n"
    files = (patch_info or {}).get("diff", {}).get("files") or None
    sha = gitutil.commit(root, message, paths=files)
    gitutil.push(root, f"https://github.com/{fork}.git", branch)
    body = pr_body(issue, patch_info, test_summary, model_id or config.MODEL_ID)
    pr = gh.create_pull(full_name, head=f"{gh.login}:{branch}",
                        base=repo_row.get("default_branch") or "main",
                        title=issue["title"].strip()[:200], body=body)
    return {"pr_number": pr["number"], "pr_url": pr["html_url"], "branch": branch, "sha": sha, "fork": fork}
