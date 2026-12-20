from __future__ import annotations

import json
import os
import time
from typing import Any

from . import config

LOG_NAME = "actions.jsonl"
MAX_BYTES = 5 * 1024 * 1024

# Suppresses repeated identical "skip" lines per (actor, ref) from fast-tick drains.
_last_skip: dict[tuple[str, str | None], Any] = {}


def record(
    action: str,
    *,
    actor: str,
    ref: str | None = None,
    cwd: str | None = None,
    session: str | None = None,
    detail: Any = None,
) -> None:
    # Never raises: a log failure must not break the action.
    key = (actor, ref)
    if action == "skip":
        if _last_skip.get(key) == detail:
            return
        _last_skip[key] = detail
    else:
        _last_skip.pop(key, None)
    path = config.COCKPIT_RUNTIME_DIR / LOG_NAME
    line = json.dumps(
        {
            "ts": time.time(),
            "pid": os.getpid(),
            "actor": actor,
            "action": action,
            "ref": ref,
            "cwd": cwd,
            "session": session,
            "detail": detail,
        },
        default=str,
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > MAX_BYTES:
                path.replace(path.with_name(LOG_NAME + ".1"))
        except FileNotFoundError:
            pass
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (line + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass
