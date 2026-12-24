"""Model access: OpenAI-compatible chat completions.

Configured for OpenCode Go (`/zen/go/v1`), which needs a stable
x-opencode-session header and a normal User-Agent. Model id and base URL are
config values so a plan or model change is one edit, not a code change.
"""
import json
import time
import urllib.error
import urllib.request

from . import config


class ModelUnavailable(Exception):
    """The provider refused for a reason a retry cannot fix (plan, auth, quota)."""


class Model:
    def __init__(self, base_url=None, model=None, key=None, session=None, timeout=180):
        self.base_url = (base_url or config.MODEL_BASE_URL).rstrip("/")
        self.model = model or config.MODEL_ID
        self.key = key if key is not None else config.MODEL_KEY
        self.session = session or config.MODEL_SESSION
        self.timeout = timeout
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    def _post(self, path, body, timeout=None):
        req = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body).encode(),
            headers={
                "Authorization": "Bearer " + self.key,
                "Content-Type": "application/json",
                "User-Agent": config.MODEL_UA,
                "x-opencode-session": self.session,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                msg = json.loads(raw).get("error", {})
                msg = msg.get("message", raw) if isinstance(msg, dict) else str(msg)
            except Exception:
                msg = raw[:300]
            if e.code in (401, 402, 403, 429):
                raise ModelUnavailable(f"HTTP {e.code}: {msg[:200]}")
            raise

    def chat(self, messages, max_tokens=4000, temperature=0.2, retries=2):
        body = {"model": self.model, "messages": messages,
                "max_tokens": max_tokens, "temperature": temperature}
        last = None
        for attempt in range(retries + 1):
            try:
                data = self._post("/chat/completions", body)
                self.usage["calls"] += 1
                u = data.get("usage") or {}
                self.usage["prompt_tokens"] += u.get("prompt_tokens", 0)
                self.usage["completion_tokens"] += u.get("completion_tokens", 0)
                return (data["choices"][0]["message"]["content"] or "")
            except ModelUnavailable:
                raise
            except Exception as e:  # network, 5xx, malformed
                last = e
                time.sleep(2 + attempt * 4)
        raise RuntimeError(f"model call failed: {last}")

    def available(self):
        """(ok, reason). A real call, because listing models proves nothing."""
        if not self.key:
            return False, "no model key configured"
        try:
            self.chat([{"role": "user", "content": "Reply with exactly: OK"}], max_tokens=5, retries=0)
            return True, "ok"
        except ModelUnavailable as e:
            return False, str(e)
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
