"""Git plumbing. Tokens never touch disk: auth goes through http.extraheader."""
import base64
import os
import re
import shutil
import subprocess

from . import config


class GitError(Exception):
    pass


def _auth_header(token):
    raw = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return f"AUTHORIZATION: basic {raw}"


def git(args, cwd, token=None, timeout=600, check=True, env=None):
    cmd = ["git", "-c", "safe.directory=*"]
    if token:
        cmd += ["-c", f"http.extraheader={_auth_header(token)}"]
    cmd += list(args)
    e = dict(os.environ)
    e["GIT_TERMINAL_PROMPT"] = "0"
    if env:
        e.update(env)
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=e)
    if check and p.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])} failed: {(p.stderr or p.stdout)[-600:]}")
    return p


def clone(full_name, dest, token=None, depth=80):
    token = token or config.GITHUB_TOKEN
    if os.path.exists(dest):
        shutil.rmtree(dest, ignore_errors=True)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    p = git(["clone", "--depth", str(depth), "--no-tags",
             f"https://github.com/{full_name}.git", dest], cwd=os.path.dirname(dest),
            token=token, timeout=config.CLONE_TIMEOUT, check=False)
    if p.returncode != 0:
        raise GitError(f"clone failed: {(p.stderr or p.stdout)[-400:]}")
    return dest


def current_branch(root):
    return git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root).stdout.strip()


def head_sha(root):
    return git(["rev-parse", "HEAD"], cwd=root).stdout.strip()


def status_clean(root):
    return git(["status", "--porcelain"], cwd=root).stdout.strip() == ""


def create_branch(root, branch, base="HEAD"):
    git(["checkout", "-B", branch, base], cwd=root)


def commit(root, message, name=None, email=None, paths=None):
    if paths:
        git(["add", "--"] + list(paths), cwd=root)
    else:
        git(["add", "-A"], cwd=root)
    git(["-c", f"user.name={name or config.GITHUB_LOGIN}",
         "-c", f"user.email={email or config.GITHUB_LOGIN + '@users.noreply.github.com'}",
         "commit", "-m", message], cwd=root)
    return head_sha(root)


def diff(root, base="HEAD"):
    return git(["diff", base], cwd=root).stdout


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def pad_hunks(patch, root):
    """Give a hunk that ends on a changed line the trailing context it needs.

    Models often write a hunk that stops right after the + or - line. git apply
    refuses that when the file continues below, even though the change is
    unambiguous. The lines are read from the real file, so nothing is invented.
    """
    lines = patch.splitlines()
    out, i, cur = [], 0, None
    while i < len(lines):
        line = lines[i]
        if line.startswith("+++ b/"):
            cur = line[6:].strip()
            out.append(line)
            i += 1
            continue
        m = HUNK_RE.match(line)
        if not m:
            out.append(line)
            i += 1
            continue
        old_start = int(m.group(1))
        old_count = int(m.group(2) or 1)
        new_start = int(m.group(3))
        new_count = int(m.group(4) or 1)
        i += 1
        body = []
        while i < len(lines) and not HUNK_RE.match(lines[i]) and not lines[i].startswith("diff --git"):
            body.append(lines[i])
            i += 1
        def _count(lines, plus):
            n = 0
            for l in lines:
                if l.startswith("\\"):
                    continue
                if plus and not l.startswith("+"):
                    n += 1
                elif not plus and not l.startswith("-"):
                    n += 1
            return n

        tail = body[-1] if body else ""
        if cur and tail[:1] in ("+", "-") and not tail.startswith(("+++", "---")):
            text = ""
            try:
                with open(os.path.join(root, cur), "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                text = ""
            filelines = text.splitlines()
            start = old_start + _count(body, plus=True) - 1
            add = [" " + filelines[k] for k in range(start, min(start + 3, len(filelines)))]
            if add:
                body += add
        old_count = _count(body, plus=True)
        new_count = _count(body, plus=False)
        out.append(f"@@ -{old_start},{old_count} +{new_start},{new_count} @@")
        out.extend(body)
    return "\n".join(out) + "\n"


def apply_patch(root, patch, check_only=False):
    """Apply a diff, tolerating the two formatting slips models make.

    --recount recomputes @@ line counts from the body; pad_hunks supplies the
    trailing context a hunk needs when it stops on a changed line. Both are
    formatting, not the fix itself, and the caller still verifies the result.
    """
    last = ""
    for body in (patch, pad_hunks(patch, root)):
        for extra in (["--recount"], []):
            args = ["apply"] + extra + ["--whitespace=fix"] + (["--check"] if check_only else []) + ["-"]
            p = subprocess.run(["git"] + args, cwd=root, input=body, capture_output=True,
                               text=True, timeout=120)
            if p.returncode == 0:
                return True, (p.stderr or p.stdout)[-800:]
            last = (p.stderr or p.stdout)[-800:]
    return False, last


def reset_tree(root):
    """Undo a trial patch inside our own clone."""
    git(["checkout", "--", "."], cwd=root, check=False)
    git(["clean", "-fd"], cwd=root, check=False)


def push(root, remote_url, branch, token=None, force=False):
    """Fast-forward pushes only: prforge never force-pushes."""
    if force:
        raise GitError("force push is not permitted")
    token = token or config.GITHUB_TOKEN
    p = git(["push", remote_url, f"HEAD:refs/heads/{branch}"], cwd=root, token=token, check=False)
    if p.returncode != 0:
        raise GitError(f"push failed: {(p.stderr or p.stdout)[-400:]}")
    return True


def cleanup(path):
    if path and os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)


def tree_files(root, limit=4000):
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build")]
        for f in files:
            rel = os.path.relpath(os.path.join(base, f), root)
            out.append(rel)
            if len(out) >= limit:
                return out
    return out
