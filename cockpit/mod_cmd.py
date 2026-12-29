"""`cockpit mod <verb>`: the CLI half of the cockpit Claude Code mod.

The mod (`cockpit/mod/hooks/register.tsx`) holds no cockpit logic. Each hook
runs one verb here with an argv list, so `cache.py` stays the only cell writer
and the pill rules live in Python:

  stash   --sid ID          usage JSON on stdin; writes the session cells
  stop    --sid ID --cwd P  `classic.Stop` payload on stdin; bg-tasks + idle pill
                            (always idle: crons and subagents never hold it)
  state   busy|waiting [--tool NAME]
  footer  --cwd P --sid ID  prints the band's text as JSON
  dir                       prints the delivery root the mod polls

Pill verbs act on `$CMUX_WORKSPACE_ID` and write nothing when it is unset.
Every verb exits 0 on bad input: a hook must never fail the session.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

PILL_TRIES = 3
PILL_RETRY_SECONDS = 0.3
BLOCKED_COLOR = "#f59e0b"
_BLOCKED_REASONS = {"AskUserQuestion": "question", "ExitPlanMode": "plan"}

SEPARATOR = "   "


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cockpit mod",
        description="Called by the cockpit Claude Code mod; not for typing.",
    )
    sub = p.add_subparsers(dest="verb", required=True)
    stash = sub.add_parser("stash", help="write session cells from usage JSON on stdin")
    stash.add_argument("--sid", required=True)
    stop = sub.add_parser(
        "stop", help="bg-tasks cell and idle pill from a Stop payload"
    )
    stop.add_argument("--sid", required=True)
    stop.add_argument("--cwd", required=True)
    state = sub.add_parser("state", help="pill writes for a session state change")
    state.add_argument("status", choices=("busy", "waiting"))
    state.add_argument("--tool", default="")
    footer = sub.add_parser("footer", help="print the band's text as JSON")
    footer.add_argument("--cwd", required=True)
    footer.add_argument("--sid", required=True)
    sub.add_parser("dir", help="print the delivery root")
    return p


def _model_name(raw: str) -> str:
    return re.sub(r"\s*(\([^)]*\)|\[[^\]]*\])\s*$", "", raw).strip()


def stash(sid: str, data: dict) -> None:
    """Write the session cells one usage JSON carries; skip what it lacks."""
    from cockpit.lib.cache import atomic_write, session_cache

    def put(stem: str, value: str) -> None:
        atomic_write(session_cache(stem, sid), value)

    model = data.get("model")
    if isinstance(model, str) and _model_name(model):
        put("model", _model_name(model))
    mode = data.get("permission_mode")
    if isinstance(mode, str) and mode:
        put("permission-mode", mode)
    transcript = data.get("transcript_path")
    if isinstance(transcript, str) and transcript:
        put("transcript-path", transcript)
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return
    ctx = usage.get("context")
    if isinstance(ctx, dict):
        pct, window = ctx.get("percent"), ctx.get("window")
        if isinstance(pct, int | float) and isinstance(window, int) and window > 0:
            put("context", f"{int(pct)} {window}")
    cost = usage.get("cost")
    if isinstance(cost, dict):
        usd = cost.get("usd")
        if isinstance(usd, int | float) and usd >= 0:
            put("cost", f"{float(usd):.4f}")
    limits = usage.get("rateLimits")
    if isinstance(limits, list):
        by_kind = {
            w.get("kind"): w
            for w in limits
            if isinstance(w, dict) and isinstance(w.get("percentUsed"), int | float)
        }
        fields: list[str] = []
        for kind in ("five_hour", "seven_day"):
            w = by_kind.get(kind)
            resets = w.get("resetsAt") if w else None
            if w and resets not in (None, ""):
                fields += [str(int(round(w["percentUsed"]))), str(resets)]
            else:
                fields += ["-", "-"]
        if fields != ["-"] * 4:
            put("rate-limit-5h", " ".join(fields))


def _workspace() -> str | None:
    return os.environ.get("CMUX_WORKSPACE_ID") or None


class _WorkspaceGone(Exception):
    """`list-status` says cmux no longer lists the workspace."""


def _write_pills(ws: str, pills: dict[str, tuple[str | None, str]]) -> None:
    """Set (or, with value None, clear) pills, re-reading once per try until all took.

    cmux drops an occasional write, and a lost `idle=` leaves the session
    unreachable to every nudge. Only the pills that did not take are rewritten.
    """
    from cockpit.lib.cmux import (
        _clear_status,
        _has_pill,
        _pill_value,
        _set_status,
        cmux,
    )

    def differing(
        want: dict[str, tuple[str | None, str]],
    ) -> dict[str, tuple[str | None, str]]:
        try:
            lines = cmux("list-status", "--workspace", ws).splitlines()
        except RuntimeError as e:
            # cmux says "not found" for a closed workspace; any other failure
            # reads as no pills, so the write still goes out.
            if "not found" in str(e).lower():
                raise _WorkspaceGone from e
            lines = []
        out: dict[str, tuple[str | None, str]] = {}
        for key, (value, color) in want.items():
            if value is None:
                if _has_pill(lines, key):
                    out[key] = (value, color)
                continue
            line = next((x for x in lines if x.strip().startswith(key + "=")), "")
            colored = " color=" in line and f"color={color}".lower() not in line.lower()
            if _pill_value(lines, key) != value or colored:
                out[key] = (value, color)
        return out

    try:
        pending = differing(pills)
        for attempt in range(PILL_TRIES):
            if not pending:
                return
            for key, (value, color) in pending.items():
                if value is None:
                    _clear_status(ws, key)
                else:
                    _set_status(ws, key, value, color)
            pending = differing(pending)
            if pending and attempt + 1 < PILL_TRIES:
                time.sleep(PILL_RETRY_SECONDS)
    except _WorkspaceGone:
        return


def state(status: str, tool: str) -> None:
    ws = _workspace()
    if ws is None:
        return
    blocked: tuple[str | None, str] = (None, "")
    if status != "busy":
        blocked = (_BLOCKED_REASONS.get(tool, "permission"), BLOCKED_COLOR)
    _write_pills(ws, {"idle": (None, ""), "blocked": blocked})


def stop(sid: str, data: dict) -> None:
    from cockpit.lib.claude import stash_bg_tasks
    from cockpit.lib.cmux import GREY

    stash_bg_tasks(sid, data)
    ws = _workspace()
    if ws is None:
        return
    _write_pills(ws, {"blocked": (None, ""), "idle": ("idle", GREY)})


def footer(cwd: str, sid: str) -> dict:
    """The footer's `text` (two lines, SGR colour kept), the plain `short` and `action`
    line (set only while my own PR needs me), plus the PR's
    `pr` snapshot (None without one) and the `toasts` switch the mod diffs."""
    from cockpit.footer_fields import (
        LINE1_FIELDS,
        LINE2_FIELDS,
        SESSION_FIELDS,
        SHORT_FIELDS,
        field,
    )
    from cockpit.lib.cache import _SGR_RE, cwd_cache, read_text
    from cockpit.lib.config import mod_toasts, statusline_hidden
    from cockpit.lib.gh import ACTION_TEXT
    from cockpit.lib.git import find_worktree_root

    # SGR colour plus OSC 8 link sequences; only `short` and `action` draw plain text.
    _ANSI = re.compile(_SGR_RE.pattern + r"|\x1b\]8;[^\x07\x1b]*(?:\x07|\x1b\\)")
    base = Path(cwd)
    root = find_worktree_root(base) if base.is_dir() else None
    hidden = statusline_hidden()
    values: dict[str, str] = {}
    for name in LINE1_FIELDS + LINE2_FIELDS:
        if name in SESSION_FIELDS:
            values[name] = field(name, hidden, sid, base)
        elif root is not None:
            values[name] = field(name, hidden, sid, root)

    def join(names: tuple[str, ...], plain: bool = False) -> str:
        parts = (values.get(n, "").strip() for n in names)
        parts = (_ANSI.sub("", p) if plain else p for p in parts)
        return SEPARATOR.join(p for p in parts if p)

    snapshot = read_text(cwd_cache("pr-snapshot", root)) if root else ""
    try:
        pr = json.loads(snapshot) if snapshot else None
    except ValueError:
        pr = None
    nudge = (
        _ANSI.sub("", read_text(cwd_cache("pr-nudge", root))).strip() if root else ""
    )
    num = f" #{pr['number']}" if pr and pr.get("number") else ""
    return {
        "action": f"🔔{num} {ACTION_TEXT.get(nudge, nudge)}" if nudge else "",
        "text": "\n".join(t for t in (join(LINE1_FIELDS), join(LINE2_FIELDS)) if t),
        "short": join(SHORT_FIELDS, plain=True),
        "pr": pr,
        "toasts": mod_toasts(),
    }


def _read_stdin_json() -> dict:
    try:
        data = json.loads(sys.stdin.buffer.read() or b"{}")
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.verb == "stash":
            stash(args.sid, _read_stdin_json())
        elif args.verb == "stop":
            stop(args.sid, _read_stdin_json())
        elif args.verb == "state":
            state(args.status, args.tool)
        elif args.verb == "footer":
            print(json.dumps(footer(args.cwd, args.sid)))
        elif args.verb == "dir":
            from cockpit.lib import deliver

            print(deliver.STATE_DIR)
    except Exception as e:
        print(f"cockpit mod {args.verb}: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
