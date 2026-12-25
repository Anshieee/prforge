"""Lane two: documentation fixes that can be verified mechanically.

The point of this lane is that the check does not need a test suite. Every
defect here has a check that answers yes or no on its own:

- a link that does not resolve          -> after the fix it resolves, and the dead one is gone
- a flag the docs mention but code lacks -> after the fix the flag exists in code, or the mention is gone
- a path the docs reference but the repo lacks -> after the fix the path exists, or the reference is gone

A typo is not in this lane: "the word was misspelled" cannot be checked by a
machine without a dictionary that knows this project's vocabulary, and a
confident wrong "typo fix" is exactly the failure mode this system exists to
avoid.
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

DOC_SUFFIXES = (".md", ".rst", ".txt", ".adoc")
DOC_DIRS = ("docs", "doc", "documentation", "website/docs")
CODE_SUFFIXES = (".py", ".js", ".ts", ".tsx", ".go", ".rs", ".rb", ".sh")
URL_RE = re.compile(r"https?://[^\s\)\]\"'<>,]+")
FLAG_RE = re.compile(r"(?<![\w-])(--[a-z][a-z0-9][a-z0-9-]{1,30})(?![\w-])")
PATH_RE = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|js|ts|tsx|go|rs|sh|json|toml|ya?ml|cfg|ini|txt|md))`")
MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
HEADING_RE = re.compile(r"^#{1,6}\s+(.*?)\s*#*\s*$")
SKIP_FRAGMENTS = re.compile(r"^(L\d+|readme|top|toc)$", re.I)


def slugify(heading):
    """GitHub's heading anchor: lower case, punctuation dropped, spaces to dashes."""
    text = re.sub(r"[`*_~]", "", heading or "").strip().lower()
    text = re.sub(r"[^a-z0-9 \-]", "", text)
    return re.sub(r"\s+", "-", text).strip("-")


def anchors(text):
    out = set()
    for line in (text or "").splitlines():
        m = HEADING_RE.match(line)
        if m:
            out.add(slugify(m.group(1)))
    return out


class Defect:
    def __init__(self, kind, path, line, token, evidence, severity=1, line_text=""):
        self.kind = kind
        self.path = path
        self.line = line
        self.token = token
        self.evidence = evidence
        self.severity = severity
        self.line_text = line_text

    def as_dict(self):
        return {"kind": self.kind, "path": self.path, "line": self.line,
                "token": self.token, "evidence": self.evidence}

    def __repr__(self):
        return f"<{self.kind} {self.path}:{self.line} {self.token}>"


# A flag on a line that invokes pip, npm or docker belongs to that tool, not to
# the project. Reporting it as a missing project flag is a false positive that
# would waste a maintainer's time, which is the one thing this system must not do.
EXTERNAL_TOOL_RE = re.compile(
    r"\b(pip3?|npm|npx|yarn|pnpm|poetry|conda|cargo|rustup|docker|podman|apt|apt-get|brew|"
    r"git|go get|go install|make|curl|wget|sudo|systemctl|kubectl|helm|terraform)\b", re.I)

UNIVERSAL_FLAGS = {
    "--help", "--version", "--verbose", "--quiet", "--debug", "--force", "--yes", "--dry-run",
    "--upgrade", "--no-deps", "--user", "--global", "--save", "--save-dev", "--dev", "--prod",
    "--recursive", "--editable", "--no-cache", "--no-input", "--pre", "--index-url", "--target",
    "--prefix", "--config", "--silent", "--frozen", "--locked", "--all-extras", "--no-install",
}

BADGE_HOSTS = ("img.shields.io", "shields.io", "badgen.net", "badge.fury.io", "codecov.io",
               "coveralls.io", "travis-ci.org", "travis-ci.com", "circleci.com", "app.codacy.com",
               "api.codeclimate.com", "deps.rs", "badge.wtf", "opencollective.com")


# GitHub renders these for humans and answers 404 to plain clients, so they are
# not evidence of a broken link.
NOISE_PATHS = ("/stargazers", "/forks", "/watchers", "/network", "/graphs", "/pulse", "/community")
# a docs page may point at a server the reader runs themselves: never a defect
LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "[::1]", "example.com", "example.org",
               "example.net", "your-domain.com", "yourdomain.com")


def _is_badge(url):
    low = url.lower()
    if any(h in low for h in BADGE_HOSTS) or "/badge" in low:
        return True
    return "github.com/" in low and any(p in low for p in NOISE_PATHS)


def doc_files(root, limit=40):
    """Documentation files, README first."""
    out = []
    for name in sorted(os.listdir(root)):
        if name.lower().startswith("readme") and name.endswith(DOC_SUFFIXES):
            out.append(name)
    for d in DOC_DIRS:
        base = os.path.join(root, d)
        if not os.path.isdir(base):
            continue
        for cur, dirs, files in os.walk(base):
            dirs[:] = [x for x in dirs if x not in ("node_modules", ".git", "build", "dist")]
            for f in sorted(files):
                if f.endswith(DOC_SUFFIXES):
                    out.append(os.path.relpath(os.path.join(cur, f), root))
                if len(out) >= limit:
                    return out[:limit]
    return out[:limit]


def read(path, limit=200000):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def code_text(root, limit_bytes=4_000_000):
    """Concatenated source text, for 'does this flag exist anywhere in code'."""
    chunks, total = [], 0
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "build", "dist",
                                                ".venv", "venv", "target", "vendor")]
        for f in files:
            if not f.endswith(CODE_SUFFIXES):
                continue
            p = os.path.join(cur, f)
            try:
                if os.path.getsize(p) > 400000:
                    continue
            except OSError:
                continue
            chunks.append(read(p, 400000))
            total += len(chunks[-1])
            if total >= limit_bytes:
                return "\n".join(chunks)
    return "\n".join(chunks)


def cli_names(root):
    """Names of the commands this project actually ships.

    A flag is only evidence of a docs defect when the line it sits on invokes
    one of these. Without that scoping, any line mentioning --add or --name
    looks like a documented flag of the project, which is how a wrong PR gets
    written. No names found means no flag defects at all: fail closed.
    """
    names = set()
    for rel in ("setup.py", "setup.cfg", "pyproject.toml"):
        text = read(os.path.join(root, rel))
        if not text:
            continue
        for m in re.finditer(r"console_scripts", text):
            for line in text[m.end():m.end() + 2000].splitlines()[:40]:
                mm = re.match(r"\s*['\"]?([A-Za-z0-9_.-]{3,})['\"]?\s*=", line)
                if mm:
                    names.add(mm.group(1))
        for m in re.finditer(r"^\s*([A-Za-z0-9_.-]{3,})\s*=\s*['\"][A-Za-z0-9_.]+:", text, re.M):
            names.add(m.group(1))
    cargo = read(os.path.join(root, "Cargo.toml"))
    for m in re.finditer(r"\[\[bin\]\](.*?)(?=\n\[|\Z)", cargo, re.S):
        nm = re.search(r"name\s*=\s*\"([^\"]+)\"", m.group(1))
        if nm:
            names.add(nm.group(1))
    pkg = read(os.path.join(root, "package.json"))
    try:
        data = json.loads(pkg) if pkg else {}
    except ValueError:
        data = {}
    if isinstance(data, dict):
        b = data.get("bin")
        if isinstance(b, str) and data.get("name"):
            names.add(str(data["name"]))
        elif isinstance(b, dict):
            names.update(b.keys())
        if data.get("name"):
            names.add(str(data["name"]))
    # a top-level package directory is what people type for `python -m pkg`
    try:
        for entry in os.listdir(root):
            if entry in ("tests", "test", "docs", "doc", "scripts", "src", "examples"):
                continue
            if entry.endswith(".py") and entry not in ("setup.py", "conftest.py", "__init__.py"):
                names.add(entry[:-3])
            if os.path.isdir(os.path.join(root, entry)) and os.path.exists(
                    os.path.join(root, entry, "__init__.py")):
                names.add(entry)
    except OSError:
        pass
    return {n for n in names if n and len(n) > 2 and not n.startswith(".")}


def url_state(url, timeout=6, opener=None):
    """One of "ok", "dead" or "unknown" for a URL.

    Only a 4xx/5xx answer is evidence of a dead link. A redirect a browser
    follows, a host that refuses robots, a timeout or a TLS complaint are
    "unknown": reporting those as broken is how a wrong PR gets written.
    """
    opener = opener or urllib.request.urlopen
    req = urllib.request.Request(url, method="GET",
                                 headers={"User-Agent": "Mozilla/5.0 (prforge link check)"})
    try:
        with opener(req, timeout=timeout) as r:
            code = getattr(r, "status", 200) or 200
            if 200 <= code < 400:
                return "ok"
            return "dead" if code >= 400 else "unknown"
    except urllib.error.HTTPError as e:
        if e.code in (403, 405, 429):   # blocked to robots, not dead
            return "ok"
        return "dead" if e.code >= 400 else "unknown"
    except Exception:
        return "unknown"


def url_ok(url, timeout=6, opener=None):
    """True only when the URL is known to resolve."""
    return url_state(url, timeout=timeout, opener=opener) == "ok"


def find_defects(root, check_links=True, max_links=25, opener=None):
    """Mechanical defects in the docs. No model, no judgement."""
    defects = []
    files = doc_files(root)
    tree = set()
    for cur, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "build", "dist", ".venv", "target")]
        for n in names:
            tree.add(os.path.relpath(os.path.join(cur, n), root))
    code = code_text(root)
    names = cli_names(root)

    checked = 0
    found_dead = False
    for rel in files:
        text = read(os.path.join(root, rel))
        if not text:
            continue
        if found_dead:
            break
        for i, line in enumerate(text.splitlines(), 1):
            for url in URL_RE.findall(line):
                if checked >= max_links:
                    break
                checked += 1
                clean = url.rstrip(".,;:")
                if _is_badge(clean) or any(ord(ch) > 127 for ch in clean):
                    continue
                host = clean.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0]
                if host in LOCAL_HOSTS:
                    continue
                if (check_links and url_state(clean, opener=opener) == "dead"
                        and url_state(clean, opener=opener) == "dead"):
                    defects.append(Defect("dead_link", rel, i, clean,
                                          f"{clean} does not resolve", severity=3,
                                          line_text=line))
                    found_dead = True
                    break
            for target in MD_LINK_RE.findall(line):
                if target.startswith(("http://", "https://", "mailto:", "//", "#!")):
                    continue
                if any(ch in target for ch in "{}<>$"):
                    continue
                path_part, _, frag = target.partition("#")
                if not path_part:      # same-file anchor
                    if frag and not SKIP_FRAGMENTS.match(frag) and slugify(frag) not in anchors(text):
                        defects.append(Defect("bad_anchor", rel, i, "#" + frag,
                                              f"the anchor #{frag} does not match any heading in {rel}",
                                              severity=3, line_text=line))
                    continue
                clean_path = urllib.parse.unquote(path_part).split("?")[0]
                if clean_path.startswith("./"):
                    clean_path = clean_path[2:]
                if not clean_path:
                    continue
                resolved = os.path.normpath(os.path.join(os.path.dirname(rel), clean_path))
                if resolved.startswith(".."):
                    # a link that climbs out of the repo is written for GitHub's web
                    # view (../../releases/tag), not a file in the tree: not our call
                    continue
                if (os.path.exists(os.path.join(root, resolved))
                        or os.path.exists(os.path.join(root, clean_path))):
                    if frag and not SKIP_FRAGMENTS.match(frag):
                        other = read(os.path.join(root, resolved)) or read(os.path.join(root, clean_path))
                        if other and slugify(frag) not in anchors(other):
                            defects.append(Defect("bad_anchor", rel, i, clean_path + "#" + frag,
                                                  f"the anchor #{frag} does not match any heading in {clean_path}",
                                                  severity=3, line_text=line))
                    continue
                # the file it points at is not in the repo at that path; only report it
                # when the name exists nowhere, so a generated or moved-but-present file
                # is never called broken
                base_name = os.path.basename(clean_path)
                if base_name and not any(t.endswith("/" + base_name) or t == base_name for t in tree):
                    defects.append(Defect("dead_rel_link", rel, i, path_part,
                                          f"the link target {path_part} does not exist in the repository",
                                          severity=3, line_text=line))
                    found_dead = True
                    break

            external = bool(EXTERNAL_TOOL_RE.search(line))
            own_cli = any(re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", line) for n in names)
            for flag in FLAG_RE.findall(line):
                if external or not own_cli or flag in UNIVERSAL_FLAGS:
                    continue
                if flag not in code:
                    defects.append(Defect("missing_flag", rel, i, flag,
                                          f"{flag} is documented but does not appear in the code",
                                          severity=2, line_text=line))
            for token in PATH_RE.findall(line):
                if token.startswith("/"):
                    continue        # an absolute path names a file on a host, not in the repo
                if token.split("/")[0].isupper() and len(token.split("/")[0]) > 2:
                    continue        # XINFERENCE_HOME/x.json is a variable, not a repo path
                if any(ch in token for ch in "$<>{}"):
                    continue
                tok = token[2:] if token.startswith("./") else token
                if tok in tree:
                    continue
                if any(t.endswith("/" + tok) for t in tree):
                    continue
                if "/" not in tok and not tok.endswith(CODE_SUFFIXES):
                    continue
                defects.append(Defect("missing_path", rel, i, tok,
                                      f"{tok} is referenced but does not exist in the repository",
                                      severity=2, line_text=line))
    # best first: a dead link is the most obviously wrong thing in a README
    defects.sort(key=lambda d: (-d.severity, d.path, d.line))
    return defects


def _plain(text):
    text = URL_RE.sub(" ", text or "")
    text = re.sub(r"\]\([^)]*\)", "]", text)   # drop link targets, keep the words
    text = re.sub(r"[`*_\[\]()<>|#]", " ", text)
    return " ".join(text.split())


def sentence_survives(old_line, text, min_words=4):
    """The words of the old line (without links) are still there, in order."""
    needle = _plain(old_line)
    if len([w for w in needle.split() if len(w) > 2]) < min_words:
        return False
    return needle in _plain(text)


def verify_fix(root, defect, opener=None):
    """The mechanical check that the defect is actually gone.

    Returns (ok, evidence). Fails closed: anything we cannot check is not a fix.
    """
    path = os.path.join(root, defect.path)
    text = read(path)
    if not text:
        return False, f"{defect.path} is gone or unreadable"
    if defect.kind == "dead_link":
        if defect.token in text:
            return False, f"the dead URL {defect.token} is still in {defect.path}"
        new_urls = [u for u in URL_RE.findall(text) if u not in (defect.token,)]
        if new_urls:
            ok = any(url_ok(u.rstrip(".,;:"), opener=opener) for u in new_urls[:5])
            if ok:
                return True, "the replacement link resolves"
        # removing a link that is dead is a fix too, but only if the sentence it
        # lived in is still there and readable: deleting the line is not a fix
        if sentence_survives(defect.line_text, text):
            return True, "the dead link was removed and the sentence kept"
        return False, "no replacement link resolves and the sentence is gone"
    if defect.kind == "dead_rel_link":
        target = urllib.parse.unquote(defect.token).split("#")[0].split("?")[0]
        if target.startswith("./"):
            target = target[2:]
        resolved = os.path.normpath(os.path.join(os.path.dirname(defect.path), target))
        if os.path.exists(os.path.join(root, resolved)):
            return True, "the link now points at a file that exists"
        if defect.token in text:
            return False, f"the dead link {defect.token} is still in {defect.path}"
        if sentence_survives(defect.line_text, text):
            return True, "the dead link was removed and the sentence kept"
        return False, "the link is gone but the target still does not exist and the sentence went with it"
    if defect.kind == "bad_anchor":
        path_part, _, frag = defect.token.partition("#")
        target_file = path_part or defect.path
        resolved = os.path.normpath(os.path.join(os.path.dirname(defect.path), target_file))
        body = read(os.path.join(root, resolved)) or read(os.path.join(root, target_file))
        if not body:
            return False, f"{target_file} is gone or unreadable"
        if defect.token in text:
            if slugify(frag) in anchors(body) or any(a.startswith(slugify(frag)) for a in anchors(body)):
                return True, f"the anchor #{frag} now matches a heading"
            return False, f"the anchor #{frag} still matches no heading in {target_file}"
        return True, "the broken anchor is gone"
    if defect.kind == "missing_flag":
        if defect.token in text:
            if defect.token in code_text(root):
                return True, f"{defect.token} now exists in the code"
            return False, f"{defect.token} is still documented and still absent from the code"
        return True, f"the mention of {defect.token} is gone"
    if defect.kind == "missing_path":
        if defect.token in text:
            exists = os.path.exists(os.path.join(root, defect.token))
            return (True, "the path now exists") if exists else (False, f"{defect.token} still does not exist")
        return True, "the broken path reference is gone"
    return False, f"unknown defect kind {defect.kind}"


def prompt_for(defect, root):
    """A narrow instruction: fix this one thing, change nothing else."""
    text = read(os.path.join(root, defect.path))
    lines = text.splitlines()
    start = max(0, defect.line - 12)
    end = min(len(lines), defect.line + 12)
    window = "\n".join(f"{i+1}: {lines[i]}" for i in range(start, end))
    return (
        f"File: {defect.path}\n"
        f"Problem ({defect.kind}): {defect.evidence}\n"
        f"Token: {defect.token}\n\n"
        f"Context around line {defect.line}:\n{window}\n\n"
        "Fix exactly this problem in this file with the smallest possible edit. "
        "Do not reformat, do not touch other lines, do not change other files. "
        "Output one unified diff in a ```diff block."
    )
