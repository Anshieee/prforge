"""Git plumbing. Tokens never touch disk: auth goes through http.extraheader."""
import base64
import os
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


def commit(root, message, name=None, email=None):
    git(["add", "-A"], cwd=root)
    git(["-c", f"user.name={name or config.GITHUB_LOGIN}",
         "-c", f"user.email={email or config.GITHUB_LOGIN + '@users.noreply.github.com'}",
         "commit", "-m", message], cwd=root)
    return head_sha(root)


def diff(root, base="HEAD"):
    return git(["diff", base], cwd=root).stdout


def apply_patch(root, patch, check_only=False):
    args = ["apply", "--whitespace=fix"] + (["--check"] if check_only else []) + ["-"]
    p = subprocess.run(["git", "apply", "--whitespace=fix"] + (["--check"] if check_only else []) + ["-"],
                       cwd=root, input=patch, capture_output=True, text=True, timeout=120)
    return p.returncode == 0, (p.stderr or p.stdout)[-800:]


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
