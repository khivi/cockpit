"""Claude Code-side: parse statusLine stdin JSON, write session caches.

Cockpit's statusLine command (`cockpit/statusline.py`) reads Claude Code's
JSON blob from stdin once per render and calls `stash_from_stdin` here.
Six session-scoped caches get populated:

  - `context[-$sid]`         : "<pct> <limit>"
  - `transcript-path[-$sid]` : path to the current session JSONL
  - `rate-limit-5h[-$sid]`   : "<pct5> <resets5> [<pct7> <resets7>]", "-" for a missing window
  - `model[-$sid]`           : display name with trailing "( ... )" stripped
  - `permission-mode[-$sid]` : raw mode string (default / plan / acceptEdits / bypassPermissions)
  - `cost[-$sid]`            : "<usd>" — running session spend in USD

`stash_bg_tasks` writes `bg-tasks[-$sid]` ("<agents> <shells> <monitors>") from
the Stop hook payload, called by `cockpit idle-pill stop`.

These caches are the *only* place those Claude Code-side values can be
captured — `gh` doesn't know rate limits, the daemon can't see the
transcript path. So this module is the sole writer for the session-scoped
slice of the cship cache; the cship/PR-side writers live in `lib.cship`.

No cship binary invocation lives here. The statusline entry-point
(`cockpit/statusline.py`) handles the hand-off to cship after this returns.
"""

from __future__ import annotations

import calendar
import contextlib
import json
import os
import re
import time
from pathlib import Path

from .cache import atomic_write, session_cache


def stash_from_stdin(blob: bytes) -> tuple[bytes, str | None]:
    """Parse Claude Code's statusLine stdin JSON, populate session caches,
    return `(mutated_blob, session_id)`.

    Mutations on the JSON before it's handed downstream:
      - strip trailing " (...)" suffix from `model.display_name`
        (e.g. "Opus 4.7 (1M context)" → "Opus 4.7") so cship's display
        module shows the bare model name.

    Returns the original bytes when nothing was mutated, so callers that
    pipe to cship don't pay a re-encode cost per render. Never raises —
    malformed input yields `(blob, None)` and writes no caches.
    """
    if not blob:
        return blob, None
    try:
        data = json.loads(blob)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return blob, None
    if not isinstance(data, dict):
        return blob, None

    sid = data.get("session_id") if isinstance(data.get("session_id"), str) else None

    mutated = False
    model = data.get("model")
    if isinstance(model, dict):
        name = model.get("display_name")
        if isinstance(name, str):
            stripped = re.sub(r"\s*\([^)]*\)\s*$", "", name)
            if stripped != name:
                model["display_name"] = stripped
                mutated = True
            if stripped:
                atomic_write(session_cache("model", sid), stripped)

    mode = data.get("permission_mode")
    if isinstance(mode, str) and mode:
        atomic_write(session_cache("permission-mode", sid), mode)

    transcript = data.get("transcript_path")
    if isinstance(transcript, str) and transcript:
        atomic_write(session_cache("transcript-path", sid), transcript)

    ctx = data.get("context_window")
    if isinstance(ctx, dict):
        pct = ctx.get("used_percentage")
        limit = ctx.get("context_window_size")
        if isinstance(pct, int | float) and isinstance(limit, int) and limit > 0:
            atomic_write(session_cache("context", sid), f"{int(pct)} {int(limit)}")

    cost = data.get("cost")
    if isinstance(cost, dict):
        usd = cost.get("total_cost_usd")
        if isinstance(usd, int | float) and usd >= 0:
            atomic_write(session_cache("cost", sid), f"{float(usd):.4f}")

    rate_limits = data.get("rate_limits")
    if isinstance(rate_limits, dict):
        fields: list[str] = []
        for window in ("five_hour", "seven_day"):
            w = rate_limits.get(window)
            pct = w.get("used_percentage") if isinstance(w, dict) else None
            resets = w.get("resets_at") if isinstance(w, dict) else None
            if isinstance(pct, int | float) and resets not in (None, ""):
                fields += [str(int(round(pct))), str(resets)]
            else:
                fields += ["-", "-"]
            # cship 1.7.x parses Claude Code's JSON itself and rejects the
            # WHOLE render (blank stdout, error to stderr) if any field
            # type-mismatches its expectations — e.g. `resets_at` as an
            # ISO string when it expects u64. Coerce ISO → epoch in the
            # outgoing blob so cship can't blackout the footer.
            if isinstance(w, dict) and isinstance(resets, str):
                epoch = iso_to_epoch(resets)
                if epoch is not None:
                    w["resets_at"] = epoch
                    mutated = True
        if fields[:2] != ["-", "-"] or fields[2:] != ["-", "-"]:
            value = " ".join(fields if fields[2] != "-" else fields[:2])
            atomic_write(session_cache("rate-limit-5h", sid), value)

    if not mutated:
        return blob, sid
    return json.dumps(data).encode("utf-8"), sid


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


def stash_bg_tasks(blob: bytes) -> None:
    """Write `bg-tasks-<sid>` = "<agents> <shells> <monitors>" from a Stop payload.

    `background_tasks` exists only on the Stop hook input, never on the
    statusLine stdin. An absent array (`StopFailure` carries none; an
    unreachable task registry omits it) leaves the cell as it was. Never raises.
    """
    try:
        data = json.loads(blob)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return
    if not isinstance(data, dict):
        return
    sid = data.get("session_id")
    if not isinstance(sid, str) or not sid:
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
