from __future__ import annotations

import os
import re
import sys
import time
import uuid
from pathlib import Path

from .config import COCKPIT_RUNTIME_DIR

STATE_DIR = COCKPIT_RUNTIME_DIR / "seed-bodies"
COMMAND = "cockpit-seed"
COMMAND_PATH = Path.home() / ".claude" / "commands" / f"{COMMAND}.md"
RETAIN_SECONDS = 3600

# The id arrives from `$ARGUMENTS`, so it is validated before it names a file.
_ID_RE = re.compile(r"[0-9a-f]{12}")


def command_installed() -> bool:
    return COMMAND_PATH.is_file()


def token(seed_id: str) -> str:
    return f"/{COMMAND} {seed_id}"


def _prune(now: float) -> None:
    try:
        entries = list(STATE_DIR.glob("*.txt"))
    except OSError:
        return
    for path in entries:
        try:
            if now - path.stat().st_mtime > RETAIN_SECONDS:
                path.unlink()
        except OSError:
            continue


def write(text: str) -> str | None:
    """Return the stored body's id, or None when unwritable (caller then types the body)."""
    seed_id = uuid.uuid4().hex[:12]
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        _prune(time.time())
        path = STATE_DIR / f"{seed_id}.txt"
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError as e:
        print(f"  warn: could not store seed body: {e}", flush=True)
        return None
    return seed_id


def read(seed_id: str) -> str | None:
    if not _ID_RE.fullmatch(seed_id):
        return None
    try:
        return (STATE_DIR / f"{seed_id}.txt").read_text(encoding="utf-8")
    except OSError:
        return None


def main(argv: list[str]) -> int:
    seed_id = argv[0].strip() if len(argv) == 1 else ""
    body = read(seed_id)
    if body is None:
        print(
            f"cockpit seed: no stored task for id {seed_id!r} — it expired or "
            "was never written. Ask the user what this session should work on."
        )
        return 0
    sys.stdout.write(body)
    return 0
