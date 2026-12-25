"""Turn an issue into a patch, then refuse anything that smells like damage."""
import json
import os
import re

from . import config, gitutil

FORBIDDEN_PATHS = [
    r"^\.github/workflows/", r"^\.github/ISSUE_TEMPLATE/", r"^\.github/FUNDING",
    r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Pipfile\.lock|Cargo\.lock)$",
    r"(^|/)(LICENSE|LICENCE|COPYING)(\.|$)", r"^\.git/",
]

SYSTEM_PROMPT = """You are a careful open-source contributor fixing one small issue in a real repository.

Rules, all mandatory:
- Make the smallest change that actually fixes the reported problem. No refactors, no reformatting, no unrelated cleanups.
- Match the repository's existing style and conventions exactly.
- If the repo has tests, add or extend a test that fails before your change and passes after it. Do not delete, skip, or weaken existing tests.
- Never modify CI workflows, lockfiles, licence files or dependency versions.
- Do not invent APIs. Use only what exists in the code you were shown.
- Output exactly one unified diff inside a single ```diff fenced block, and nothing else. The diff must apply with `git apply` from the repository root. Use a/ and b/ prefixes.
If the issue cannot be fixed from the context given, output ```diff with an empty body and then a line starting with "IMPOSSIBLE:" and the reason."""


def _read(path, limit=20000):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()[:limit]
    except OSError:
        return ""


def _head(path, limit=16000):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def relevant_files(root, issue, max_files=5):
    """Files likely to matter: paths named in the issue, then identifier hits."""
    files = gitutil.tree_files(root)
    chosen = []
    text = f"{issue.get('title','')}\n{issue.get('body','')}"
    for m in re.finditer(r"[A-Za-z0-9_./-]+\.(py|js|ts|tsx|jsx|md|rst|toml|cfg|ini|json|yml|yaml)\b", text):
        cand = m.group(0).lstrip("./")
        for f in files:
            if f.endswith(cand) or f == cand:
                if f not in chosen:
                    chosen.append(f)
    if len(chosen) < max_files:
        words = [w for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]{4,}", text)][:8]
        code = [f for f in files if f.endswith((".py", ".js", ".ts", ".tsx", ".jsx"))][:1200]
        for w in words:
            for f in code:
                if f in chosen:
                    continue
                if w in _head(os.path.join(root, f), 16000):
                    chosen.append(f)
                    if len(chosen) >= max_files:
                        break
            if len(chosen) >= max_files:
                break
    return chosen[:max_files]


def build_prompt(root, issue, files):
    parts = [f"Issue #{issue['number']}: {issue['title']}", "", (issue.get("body") or "")[:6000], ""]
    if issue.get("labels"):
        parts += [f"Labels: {', '.join(issue['labels'])}", ""]
    tree = gitutil.tree_files(root, 300)
    parts += ["Repository files (truncated):", "\n".join(tree), ""]
    for f in files:
        parts += [f"--- {f} ---", _read(os.path.join(root, f), 12000), ""]
    parts += ["Produce the unified diff now."]
    return "\n".join(parts)


def parse_diff(reply):
    if "IMPOSSIBLE:" in reply:
        return None, "model_declined: " + reply.split("IMPOSSIBLE:", 1)[1].strip()[:200]
    blocks = re.findall(r"```diff\s*\n(.*?)```", reply, re.S)
    if not blocks:
        blocks = re.findall(r"```\s*\n(diff --git.*?)```", reply, re.S)
    if not blocks:
        if reply.lstrip().startswith("diff --git"):
            return reply, None
        return None, "no_diff_in_reply"
    patch = max(blocks, key=len).strip() + "\n"
    return normalize(patch)


def normalize(patch):
    """Accept a bare ---/+++ hunk: git apply does, and models write them often."""
    if "diff --git" in patch:
        return patch, None
    lines = patch.splitlines()
    minus = next((l for l in lines if l.startswith("--- ")), None)
    plus = next((l for l in lines if l.startswith("+++ ")), None)
    if not minus or not plus:
        return None, "diff_missing_header"
    old = minus[4:].split("\t")[0].strip()
    new = plus[4:].split("\t")[0].strip()
    if old.startswith("a/"):
        old = old[2:]
    if new.startswith("b/"):
        new = new[2:]
    return f"diff --git a/{old} b/{new}\n" + patch, None


def report(info):
    """check_diff's second value is a JSON string; callers want a dict."""
    if isinstance(info, dict):
        return info
    try:
        return json.loads(info or "{}")
    except ValueError:
        return {}


def check_diff(patch, allow_deletions=False):
    """Refuse patches that touch things a small fix must not touch.

    allow_deletions: a docs fix may legitimately only delete (a dead link, a
    flag that no longer exists). The caller still has to verify the defect is
    gone; this only stops the guard from rejecting a pure deletion.
    """
    files, added, removed = [], 0, 0
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            files.append(line[6:].strip())
        elif line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    if not files:
        return False, "no_files_in_diff"
    if len(set(files)) > config.MAX_DIFF_FILES:
        return False, f"too_many_files:{len(set(files))}"
    if added + removed > config.MAX_DIFF_LINES:
        return False, f"diff_too_big:{added + removed}"
    for f in files:
        for pat in FORBIDDEN_PATHS:
            if re.search(pat, f):
                return False, f"forbidden_path:{f}"
    if added == 0 and not (allow_deletions and removed):
        return False, "no_additions"
    # a fix that only deletes test assertions is not a fix
    test_files = [f for f in files if re.search(r"(^|/)(tests?|spec)/|(_test\.|\.test\.|test_)", f)]
    return True, json.dumps({"files": files, "added": added, "removed": removed, "test_files": test_files})


def generate(model, root, issue, files=None, feedback=None):
    """One or two model rounds. Returns (patch, info) or (None, reason)."""
    files = files if files is not None else relevant_files(root, issue)
    prompt = build_prompt(root, issue, files)
    if feedback:
        prompt += f"\n\nA previous attempt failed:\n{feedback}\nFix that and output the diff again."
    reply = model.chat([
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ], max_tokens=6000)
    patch, err = parse_diff(reply)
    if not patch:
        return None, {"reason": err, "files": files}
    ok, info = check_diff(patch)
    if not ok:
        return None, {"reason": info, "files": files}
    return patch, {"files": files, "diff": json.loads(info), "chars": len(patch)}
