"""Send the report through the Gmail connector from a headless Claude run."""
import json
import subprocess
import tempfile
from pathlib import Path

import yaml

from .config import CONFIG

SEND_TOOL = "mcp__claude_ai_Gmail__send_message"


def recipient() -> str:
    return yaml.safe_load((CONFIG / "local.yaml").read_text())["email_to"]


def send(subject: str, html_path: Path) -> dict:
    prompt = (f"Read the file {html_path}. Then call {SEND_TOOL} exactly once with "
              f"to=[{json.dumps(recipient())}], subject={json.dumps(subject)}, and htmlBody set to the "
              "file's full contents, unchanged. Do not edit, shorten or summarise it. "
              'Finally reply with JSON {"sent": true, "id": "<message id>"} or {"sent": false, "error": "..."}.')
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run(
            ["claude", "-p", "--no-session-persistence", "--model", "sonnet",
             "--tools", "Read", "--allowedTools", f"Read {SEND_TOOL}",
             "--output-format", "json", "--json-schema", json.dumps({
                 "type": "object", "required": ["sent"],
                 "properties": {"sent": {"type": "boolean"}, "id": {"type": "string"},
                                "error": {"type": "string"}}})],
            input=prompt, capture_output=True, text=True, cwd=cwd, timeout=600)
    out = json.loads(r.stdout)
    return out.get("structured_output") or {"sent": False, "error": str(out.get("result"))[:300]}


def imessage(text: str) -> bool:
    """Short alert to the user's phone via Messages (number in config/local.yaml)."""
    to = yaml.safe_load((CONFIG / "local.yaml").read_text()).get("imessage_to")
    if not to:
        return False
    script = ('on run argv\n tell application "Messages"\n'
              '  set p to participant (item 1 of argv) of (1st account whose service type = iMessage)\n'
              '  send (item 2 of argv) to p\n end tell\nend run')
    try:
        r = subprocess.run(["osascript", "-e", script, to, text], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        print("imessage: Messages did not respond (automation permission pending?)")
        return False
    return r.returncode == 0


def imessage_file(path: Path) -> bool:
    """Attach a file via Messages. It must be sent from ~/Pictures/share or it silently drops."""
    to = yaml.safe_load((CONFIG / "local.yaml").read_text()).get("imessage_to")
    if not to:
        return False
    share = Path.home() / "Pictures" / "share"
    share.mkdir(parents=True, exist_ok=True)
    dest = share / path.name
    dest.write_bytes(path.read_bytes())
    script = ('on run argv\n tell application "Messages"\n'
              '  set p to participant (item 1 of argv) of (1st account whose service type = iMessage)\n'
              '  send ((POSIX file (item 2 of argv)) as alias) to p\n end tell\nend run')
    r = subprocess.run(["osascript", "-e", script, to, str(dest)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0
