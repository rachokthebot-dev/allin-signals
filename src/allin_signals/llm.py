"""Claude calls through headless Claude Code, so they run on the user's subscription."""
import json
import subprocess
import tempfile
import time

from .config import EXTRACT_MODEL


class LLMError(RuntimeError):
    pass


class UsageLimit(LLMError):
    """The subscription's usage window is spent; retrying before it resets is pointless."""


def ask(prompt: str, schema: dict, model: str = EXTRACT_MODEL, retries: int = 3,
        timeout: int = 1800) -> dict:
    cmd = [
        "claude", "-p",
        "--setting-sources", "",       # no user hooks, plugins or CLAUDE.md
        "--tools", "",                 # text in, JSON out
        "--strict-mcp-config",
        "--no-session-persistence",
        "--model", model,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
    ]
    last = ""
    for attempt in range(retries):
        with tempfile.TemporaryDirectory() as cwd:
            r = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                               cwd=cwd, timeout=timeout)
        try:
            out = json.loads(r.stdout)
            if not out.get("is_error") and out.get("structured_output") is not None:
                return out["structured_output"]
            last = str(out.get("result"))[:500]
        except json.JSONDecodeError:
            last = (r.stdout + r.stderr)[-500:]
        if "hit your" in last and "limit" in last:
            raise UsageLimit(last)
        time.sleep(30 * (attempt + 1))   # transient errors only
    raise LLMError(last)
