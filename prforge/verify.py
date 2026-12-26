"""Run the repository's own tests. If we cannot run them, the candidate is dropped.

Each attempt gets its own throwaway virtualenv / node_modules inside the work
directory, so nothing on the host is touched and two attempts cannot poison
each other.
"""
import json
import os
import re
import subprocess
import sys

from . import config


def _which(name):
    for p in os.environ.get("PATH", "").split(os.pathsep):
        cand = os.path.join(p, name)
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


BUILD_FILES = {"pyproject.toml", "setup.py", "setup.cfg", "package.json", "go.mod", "Cargo.toml"}
TEST_DIRS = {"tests", "test", "spec", "__tests__"}


def verifiable_from_listing(entries):
    """Decide from the repo's root listing alone whether we could run its suite.

    One API call instead of a clone, an install and a five-minute suite: most
    repos that cannot be verified are obvious from their file names.
    """
    names = {e.get("name") for e in entries if isinstance(e, dict)}
    types = {e.get("name"): e.get("type") for e in entries if isinstance(e, dict)}
    has_build = bool(names & BUILD_FILES)
    has_tests = any(types.get(n) == "dir" for n in TEST_DIRS & names)
    if has_build and has_tests:
        return True, "ok"
    if not has_build:
        return False, "no_build_config_at_root"
    return False, "no_tests_dir_at_root"


def project_root(root):
    """The directory that actually holds the build config.

    Many repos are monorepos: no setup.py at the top, the packages live one or
    two levels down (packages/<name>/pyproject.toml). If the top has no config
    and exactly one project below does, that project is the root we can test.
    Two or more is ambiguous, and we do not guess.
    """
    names = ("pyproject.toml", "setup.py", "setup.cfg", "package.json", "go.mod", "Cargo.toml")
    skip = {".git", "node_modules", "docs", "doc", "examples", "example", "tests", "test",
            ".github", "vendor", "target"}

    def has_config(path):
        return any(os.path.exists(os.path.join(path, f)) for f in names)

    if has_config(root):
        return root
    found = []
    for name in sorted(os.listdir(root)):
        sub = os.path.join(root, name)
        if not os.path.isdir(sub) or name in skip:
            continue
        if has_config(sub):
            found.append(sub)
            continue
        for inner in sorted(os.listdir(sub)):
            deeper = os.path.join(sub, inner)
            if os.path.isdir(deeper) and inner not in skip and has_config(deeper):
                found.append(deeper)
    return found[0] if len(found) == 1 else root


def _glob_tests(root, limit=5):
    found = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "build", "dist", ".venv", "venv")]
        for f in files:
            if (f.startswith("test_") and f.endswith(".py")) or f.endswith("_test.py"):
                found.append(os.path.join(base, f))
                if len(found) >= limit:
                    return found
    return found


GO_BIN = _which("go") or "/usr/local/go/bin/go"
CARGO_BIN = _which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")


def supported_languages():
    """Languages whose test runner actually exists on this host."""
    langs = {"Python", "JavaScript", "TypeScript"}
    if os.path.exists(GO_BIN):
        langs.add("Go")
    if os.path.exists(CARGO_BIN):
        langs.add("Rust")
    return langs


def toolchains():
    return {"python": sys.version.split()[0], "node": node_bin() or None,
            "go": GO_BIN if os.path.exists(GO_BIN) else None,
            "cargo": CARGO_BIN if os.path.exists(CARGO_BIN) else None}


def node_bin():
    node = _which("node") or "/opt/node/bin/node"
    npm = _which("npm") or "/opt/node/bin/npm"
    if os.path.exists(node) and os.path.exists(npm):
        return os.path.dirname(node)
    return None


def detect(root):
    """Which runner this repo uses and how to set it up. None when unknown."""
    pkg = os.path.join(root, "package.json")
    if os.path.exists(pkg):
        try:
            data = json.loads(_read(pkg))
        except ValueError:
            data = {}
        test = ((data.get("scripts") or {}).get("test") or "")
        if test and "no test specified" not in test and node_bin():
            lock = os.path.join(root, "package-lock.json")
            install = ["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"] if os.path.exists(lock) \
                else ["npm", "install", "--ignore-scripts", "--no-audit", "--no-fund"]
            return {"kind": "node", "setup": [install], "test": ["npm", "test", "--silent"],
                    "path_prefix": node_bin()}
    if os.path.exists(os.path.join(root, "go.mod")) and os.path.exists(GO_BIN):
        return {"kind": "go", "setup": [[GO_BIN, "mod", "download"]],
                "test": [GO_BIN, "test", "./..."],
                "env": {"GOCACHE": "{work}/gocache", "GOMODCACHE": "{work}/gomod",
                        "GOFLAGS": "-mod=mod", "GOPATH": "{work}/gopath"}}
    if os.path.exists(os.path.join(root, "Cargo.toml")) and os.path.exists(CARGO_BIN):
        return {"kind": "rust", "setup": [[CARGO_BIN, "fetch", "--quiet"]],
                "test": [CARGO_BIN, "test", "--quiet"],
                "env": {"CARGO_TARGET_DIR": "{work}/cargo-target",
                        "CARGO_HOME": "{work}/cargo-home"}}
    has_py_tests = bool(_glob_tests(root)) or any(
        os.path.exists(os.path.join(root, p)) for p in ("pytest.ini", "conftest.py", "tests", "test"))
    if has_py_tests:
        # alternatives, tried in order until one installs: a collection error
        # (pytest exit 2) is almost always a missing test extra, not a bad repo
        alts = []
        if os.path.exists(os.path.join(root, "pyproject.toml")):
            alts = [["pip", "install", "-q", "-e", ".[test]", "--disable-pip-version-check"],
                    ["pip", "install", "-q", "-e", ".[dev]", "--disable-pip-version-check"],
                    ["pip", "install", "-q", "-e", ".[tests]", "--disable-pip-version-check"],
                    ["pip", "install", "-q", "-e", ".", "--disable-pip-version-check"]]
        elif os.path.exists(os.path.join(root, "setup.py")):
            alts = [["pip", "install", "-q", "-e", ".", "--disable-pip-version-check"]]
        for cand in ("requirements-dev.txt", "requirements-test.txt", "requirements.txt"):
            if os.path.exists(os.path.join(root, cand)):
                alts.append(["pip", "install", "-q", "-r", cand, "--disable-pip-version-check"])
                break
        return {"kind": "python",
                "setup": [["pip", "install", "-q", "pytest", "--disable-pip-version-check"]],
                "setup_alternatives": alts,
                "test": ["pytest", "-q", "--no-header", "-p", "no:cacheprovider"]}
    return None


def _limits():
    """Kernel-enforced ceiling for a candidate's own commands.

    A suite that needs more than this is skipped, never allowed to grow until the
    machine's memory is gone. RLIMIT_AS is address space, which is what a runaway
    compiler or interpreter eats.
    """
    def apply():
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_AS,
                               (config.MAX_TEST_MEMORY_BYTES, config.MAX_TEST_MEMORY_BYTES))
        except Exception:
            pass
        try:
            import resource
            resource.setrlimit(resource.RLIMIT_CPU,
                               (config.MAX_TEST_CPU_SECONDS, config.MAX_TEST_CPU_SECONDS + 30))
        except Exception:
            pass
    return apply


def _run(cmd, cwd, env, timeout, limits=True):
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
                           preexec_fn=_limits() if limits else None)
        out = (p.stdout or "") + (p.stderr or "")
        if p.returncode != 0 and ("MemoryError" in out or "Cannot allocate memory" in out
                                  or "out of memory" in out.lower()):
            return 137, "memory_cap: the command hit the per-command memory ceiling\n" + out
        return p.returncode, out
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except FileNotFoundError as e:
        return 127, str(e)


def _venv_python(root, workdir):
    venv = os.path.join(workdir or os.path.dirname(root), "venv")
    py = os.path.join(venv, "bin", "python")
    if not os.path.exists(py):
        os.makedirs(venv, exist_ok=True)
        venv_env = dict(os.environ)
        tmp = os.path.join(os.path.dirname(venv), "tmp")
        try:
            os.makedirs(tmp, exist_ok=True)
            venv_env["TMPDIR"] = venv_env["TMP"] = venv_env["TEMP"] = tmp
        except OSError:
            pass
        code, out = _run([sys.executable, "-m", "venv", venv], os.path.dirname(venv), venv_env, 180)
        if code != 0:
            return None, out
    return py, ""


def _cmd(argv, spec, workdir):
    """Resolve a spec command to something runnable in this attempt."""
    argv = list(argv)
    if spec["kind"] == "python":
        py, err = _venv_python(spec.get("root", ""), workdir)
        if not py:
            raise RuntimeError(f"venv failed: {err[:300]}")
        if argv[0] == "pip":
            return [py, "-m", "pip"] + argv[1:]
        if argv[0] == "pytest":
            return [py, "-m", "pytest"] + argv[1:]
        return [py] + argv
    return argv


def _env(spec, workdir=""):
    env = dict(os.environ)
    for k, v in (spec.get("env") or {}).items():
        env[k] = v.replace("{work}", workdir)
    env["CI"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PIP_NO_INPUT"] = "1"
    # every byte a setup writes stays inside the candidate's own directory, so the
    # cleanup that removes the clone removes it too: pip's unpack trees in /tmp
    # were gigabytes that outlived the attempt that made them
    if workdir:
        tmp = os.path.join(workdir, "tmp")
        try:
            os.makedirs(tmp, exist_ok=True)
        except OSError:
            tmp = workdir
        for key in ("TMPDIR", "TMP", "TEMP", "PIP_CACHE_DIR", "XDG_CACHE_HOME"):
            env[key] = tmp
        env["PIP_NO_CACHE_DIR"] = "1"
    prefixes = []
    if spec.get("path_prefix"):
        prefixes.append(spec["path_prefix"])
    if spec.get("kind") == "go":
        prefixes.append(os.path.dirname(GO_BIN))
    if spec.get("kind") == "rust":
        prefixes.append(os.path.dirname(CARGO_BIN))
    if prefixes:
        env["PATH"] = os.pathsep.join(prefixes) + os.pathsep + env.get("PATH", "")
    return env


def summarize(out):
    m = re.search(r"(\d+) passed", out)
    f = re.search(r"(\d+) failed", out)
    e = re.search(r"(\d+) error", out)
    return {"passed": int(m.group(1)) if m else 0,
            "failed": int(f.group(1)) if f else 0,
            "errors": int(e.group(1)) if e else 0,
            "tail": out[-1500:]}


def run(root, spec, workdir=None, timeout=None, setup=True):
    """Set up once, then run the suite. Returns (code, output)."""
    timeout = timeout or config.TEST_TIMEOUT
    workdir = workdir or os.path.dirname(root)
    spec = dict(spec)
    spec["root"] = root
    env = _env(spec, workdir)
    if setup:
        for cmd in spec.get("setup") or []:
            try:
                resolved = _cmd(cmd, spec, workdir)
            except RuntimeError as exc:
                return 1, f"setup_failed: {exc}"
            code, out = _run(resolved, root, env, min(timeout, 900))
            if code != 0:
                return code, "setup_failed: " + out
        alts = spec.get("setup_alternatives") or []
        if alts:
            last = ""
            for cmd in alts:
                resolved = _cmd(cmd, spec, workdir)
                code, out = _run(resolved, root, env, min(timeout, 900))
                if code == 0:
                    last = ""
                    break
                last = out
            if last:
                return 2, "setup_failed: no dependency set installed\n" + last
    try:
        test_cmd = _cmd(spec["test"], spec, workdir)
    except RuntimeError as exc:
        return 1, f"test_cmd_failed: {exc}"
    return _run(test_cmd, root, env, timeout)


def verify(root, spec=None, workdir=None, timeout=None):
    """Baseline suite on the clean tree must pass before we generate anything."""
    spec = spec or detect(root)
    if not spec:
        return {"ok": False, "reason": "no_test_runner_detected", "summary": {}}
    code, out = run(root, spec, workdir=workdir, timeout=timeout)
    if code != 0:
        summary = summarize(out)
        reason = "baseline_tests_failed" if "setup_failed" not in out else "setup_failed"
        return {"ok": False, "reason": f"{reason}:{code}", "summary": summary}
    return {"ok": True, "reason": "baseline_green", "spec": spec, "summary": summarize(out)}
