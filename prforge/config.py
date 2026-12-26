"""Settings loaded from the environment file at ~/prforge/.env (0600)."""
import os
from pathlib import Path

ROOT = Path(os.environ.get("PRFORGE_ROOT", Path.home() / "prforge"))
DATA = Path(os.environ.get("PRFORGE_DATA", ROOT / "data"))
SITE = DATA / "site"
LOGS = DATA / "logs"
WORK = DATA / "work"
DB_PATH = DATA / "prforge.db"

def _load_env():
    for candidate in (ROOT / ".env", Path("/etc/prforge.env")):
        if not candidate.exists():
            continue
        for line in candidate.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

_load_env()

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_LOGIN = os.environ.get("GITHUB_LOGIN", "Anshieee")
GITHUB_API = os.environ.get("GITHUB_API", "https://api.github.com")

MODEL_BASE_URL = os.environ.get("MODEL_BASE_URL", "https://opencode.ai/zen/go/v1")
MODEL_ID = os.environ.get("MODEL_ID", "deepseek-v4.1-flash")
MODEL_KEY = os.environ.get("MODEL_KEY", "")
MODEL_SESSION = os.environ.get("MODEL_SESSION", "prforge")
MODEL_UA = os.environ.get("MODEL_UA", "ansh-prforge/0.1")

DAILY_TARGET = int(os.environ.get("DAILY_TARGET", "50"))
# The gate has never opened a real PR, so the first unblocked run is capped.
# Promotion to the full target is an explicit, recorded decision.
FIRST_BATCH_SIZE = int(os.environ.get("FIRST_BATCH_SIZE", "5"))
# how many a staged run may open before a human has looked at the rate
STAGED_CAP = int(os.environ.get("PRFORGE_STAGED_CAP", "10"))
# Parallel workers on the VM. Three is the ceiling: two OCPUs, and a shared box.
MAX_WORKERS = max(1, min(3, int(os.environ.get("MAX_WORKERS", "3"))))
MAX_PER_REPO_COOLDOWN_DAYS = int(os.environ.get("MAX_PER_REPO_COOLDOWN_DAYS", "21"))
POOL_MIN_SIZE = int(os.environ.get("POOL_MIN_SIZE", "100"))
POOL_TARGET_SIZE = int(os.environ.get("POOL_TARGET_SIZE", "160"))

# gate limits
MAX_DIFF_FILES = int(os.environ.get("MAX_DIFF_FILES", "8"))
MAX_DIFF_LINES = int(os.environ.get("MAX_DIFF_LINES", "400"))
MAX_FIX_ATTEMPTS = int(os.environ.get("MAX_FIX_ATTEMPTS", "2"))
TEST_TIMEOUT = int(os.environ.get("TEST_TIMEOUT", "900"))
# A suite that cannot finish in five minutes on a clean clone is not viable for
# a daily run: the repo is recorded and paused rather than retried.
BASELINE_TIMEOUT = int(os.environ.get("BASELINE_TIMEOUT", "300"))
# a candidate clone plus its venv peaks around 150 MB; below this much free space
# the run stops starting new candidates instead of filling the disk
MIN_FREE_BYTES = int(float(os.environ.get("PRFORGE_MIN_FREE_GB", "3")) * 1024 ** 3)
# a candidate suite may not take the box with it: address space per command
MAX_TEST_MEMORY_BYTES = int(float(os.environ.get("PRFORGE_TEST_MEMORY_GB", "4")) * 1024 ** 3)
MAX_TEST_CPU_SECONDS = int(os.environ.get("PRFORGE_TEST_CPU_SECONDS", "900"))
CLONE_TIMEOUT = int(os.environ.get("CLONE_TIMEOUT", "600"))

WEB_HOST = os.environ.get("WEB_HOST", "100.100.89.90")
WEB_PORT = int(os.environ.get("WEB_PORT", "4444"))
NTFY_URL = os.environ.get("NTFY_URL", "")

SUPPORTED_LANGUAGES = {"Python", "JavaScript", "TypeScript"}


def ensure_dirs():
    for d in (DATA, SITE, LOGS, WORK, DATA / "digest", DATA / "clones"):
        d.mkdir(parents=True, exist_ok=True)


def redacted():
    """Settings safe to print or store."""
    out = {k: v for k, v in os.environ.items() if k.startswith(("GITHUB_", "MODEL_", "POOL_", "DAILY_"))}
    for k in list(out):
        if "TOKEN" in k or "KEY" in k:
            out[k] = "<set>" if out[k] else "<missing>"
    return out
