"""Claude Code-side session cells that need parsing beyond `cockpit mod stash`.

`stash_bg_tasks` writes `bg-tasks[-$sid]` ("<agents> <shells> <monitors>")
from the `Stop` payload, called by `cockpit mod stop`. `iso_to_epoch` parses
the timestamps the footer printers read.
"""

from __future__ import annotations

import calendar
import contextlib
import os
import time
from pathlib import Path

from .cache import atomic_write, session_cache


def iso_to_epoch(ts: str) -> int | None:
    """Parse `2026-05-22T15:00:00Z` (with optional fractional seconds) to a UTC
    epoch int. Returns None on any parse failure.

    Strips fractional seconds and trailing 'Z' so `time.strptime` accepts both
    `...05Z` and `...05.123Z`, and `calendar.timegm` (inverse of `time.gmtime`)
    fixes the result as UTC regardless of the host timezone.
    """
    clean = ts.split(".", 1)[0].rstrip("Z")
    try:
        return calendar.timegm(time.strptime(clean, "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


_BG_TASK_KINDS = {"subagent": 0, "workflow": 0, "shell": 1, "monitor": 2}
# Documented labels cockpit deliberately does not count. Anything else is a
# label Claude Code renamed or added, logged so an undercount leaves a trace.
_BG_TASK_IGNORED = {"teammate", "cloud session", "MCP task"}


def _log_unknown_bg_types(types: set[str]) -> None:
    home = os.environ.get("COCKPIT_HOME")
    log = (
        Path(home) if home else Path.home() / ".config" / "cockpit"
    ) / "cmux-idle-pill.err"
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    ws = os.environ.get("CMUX_WORKSPACE_ID", "")
    with contextlib.suppress(OSError):
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as f:
            f.write(f"{stamp} [{ws}] bg-tasks: unknown task type(s) {sorted(types)}\n")


def stash_bg_tasks(sid: str, data: dict) -> None:
    """Write `bg-tasks-<sid>` = "<agents> <shells> <monitors>" from a Stop payload.

    `background_tasks` exists only on the Stop input. An absent array (`StopFailure` carries none; an
    unreachable task registry omits it) leaves the cell as it was. Never raises.
    """
    if not sid:
        return
    tasks = data.get("background_tasks")
    if not isinstance(tasks, list):
        return
    counts = [0, 0, 0]
    unknown: set[str] = set()
    for t in tasks:
        if not isinstance(t, dict) or not isinstance(t.get("type"), str):
            continue
        kind = t["type"]
        if kind not in _BG_TASK_KINDS and kind not in _BG_TASK_IGNORED:
            unknown.add(kind)
        if t.get("status") == "running" and kind in _BG_TASK_KINDS:
            counts[_BG_TASK_KINDS[kind]] += 1
    if unknown:
        _log_unknown_bg_types(unknown)
    try:
        path = session_cache("bg-tasks", sid)
        if any(counts):
            atomic_write(path, " ".join(map(str, counts)))
        else:
            path.unlink(missing_ok=True)
    except OSError:
        return
