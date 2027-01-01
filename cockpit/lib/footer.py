from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path

from . import cache as _cache
from .cache import cwd_cache, read_text, session_cache
from .claude import iso_to_epoch
from .colors import (
    CMUX_COLOR_ANSI,
    Colorizer,
    amber,
    azure,
    bold_azure,
    bold_crimson,
    bold_leaf,
    bold_orange,
    bold_ruby,
    bold_shadow,
    bold_violet,
    crimson,
    green,
    italic_shadow,
    leaf,
    orange,
    red,
    shadow,
    slate,
    yellow,
)
from .git import GitStatusCounts
from .linear import extract_ticket

SESSION_TIME_MIN_SECS = 10
POWERLINE_BRANCH = ""

ICON_REPO = "\U0001f4c1"
ICON_CONTEXT = "\U0001f9e0"
ICON_SESSION = "⌛"
ICON_BRANCH = "⎇"
ICON_AHEAD_ORIGIN = "↑"
ICON_AHEAD_BASE = "↗"
ICON_BEHIND_ORIGIN = "↓"
ICON_BEHIND_BASE = "↻"
ICON_STAGED = "●"
ICON_UNSTAGED = "✎"
ICON_UNTRACKED = "✚"
ICON_PERMISSION_MODE = "✎"
ICON_PR_NUM = "\U0001f517"
ICON_PR_TITLE = "\U0001f4c4"
ICON_PR_MUTED = "\U0001f507"
ICON_PR_NUDGE = "\U0001f514"
ICON_PR_REVIEW = "\U0001f453"
ICON_PR_COMMENTS = "\U0001f4ac"
ICON_MODEL = "\U0001f916"
ICON_SESSION_TIME = "⏱"
ICON_BG_TASKS = "⧗"
ICON_TICKET = "◫"
ICON_COST = "\U0001f4b0"

_PERMISSION_MODE_LABELS = {
    "plan": "plan",
    "acceptEdits": "accept-edits",
    "bypassPermissions": "bypass",
}
_PR_STATE_COLOR: dict[str, Colorizer] = {
    "DRAFT": bold_shadow,
    "OPEN": bold_azure,
    "REVIEW_REQUIRED": bold_orange,
    "APPROVED": bold_leaf,
    "CHANGES_REQUESTED": bold_crimson,
    "MERGED": bold_violet,
    "CLOSED": bold_ruby,
}
_PR_STATE_ICON: dict[str, str] = {
    "DRAFT": "\U0001f4dd",
    "OPEN": "\U0001f535",
    "REVIEW_REQUIRED": "\U0001f440",
    "APPROVED": "✅",
    "CHANGES_REQUESTED": "\U0001f534",
    "MERGED": "\U0001f7e3",
    "CLOSED": "⛔",
}
_PR_CHECKS_COLOR: dict[str, Colorizer] = {"✓": green, "✗": red, "•": orange, "?": red}


ATTENTION_PCT = 70


def _tier(value, steps) -> Colorizer:
    return next((c for limit, c in steps if value >= limit), slate)


def _pct_tier(pct: int) -> Colorizer:
    return _tier(pct, ((100, bold_crimson), (90, crimson), (ATTENTION_PCT, orange)))


def _cost_tier(usd: float) -> Colorizer:
    return _tier(usd, ((10.0, bold_crimson), (5.0, crimson), (2.0, orange)))


def _read_session_or_fallback(stem: str, sid: str) -> str:
    """Falls back to the newest `stem-*` cache; only for values that aren't per-session."""
    raw = read_text(session_cache(stem, sid))
    if raw or not sid:
        return raw
    try:
        files = [
            p
            for p in _cache.FLAT_CACHE_DIR.glob(f"{stem}-*")
            if p.is_file() and p.stat().st_size > 0
        ]
        return read_text(max(files, key=lambda p: p.stat().st_mtime)) if files else ""
    except OSError:
        return ""


def _ints(raw: str, n: int) -> tuple[int, ...]:
    parts = raw.split()
    try:
        return tuple(int(p) for p in parts) if len(parts) == n else (0,) * n
    except ValueError:
        return (0,) * n


def _git_state(cwd) -> tuple[str, GitStatusCounts, int, int]:
    """Read-only view of the daemon-written git-* cells; empty branch means not a repo."""
    branch = read_text(cwd_cache("git-branch", cwd))
    if not branch:
        return "", GitStatusCounts(0, 0, 0), 0, 0
    counts = GitStatusCounts(*_ints(read_text(cwd_cache("git-status", cwd)), 3))
    ahead, behind = _ints(read_text(cwd_cache("git-sync", cwd)), 2)
    return branch, counts, ahead, behind


def cached_branch(cwd) -> str:
    return read_text(cwd_cache("git-branch", cwd))


def _cell(cwd, stem: str, branch: str | None = None) -> str:
    return read_text(cwd_cache(stem, cwd)) if (branch or cached_branch(cwd)) else ""


def print_context(sid: str) -> str:
    pct, limit = _ints(read_text(session_cache("context", sid)), 2)
    if limit <= 0 or pct < ATTENTION_PCT:
        return ""
    ceiling = (
        "1M"
        if limit >= 1_000_000
        else f"{limit // 1000}k"
        if limit >= 1000
        else str(limit)
    )
    return _pct_tier(pct)(f"{ICON_CONTEXT} {pct}%/{ceiling}")


def _find_timestamp(obj) -> str | None:
    if isinstance(obj, dict):
        ts = obj.get("timestamp")
        if isinstance(ts, str) and ts:
            return ts
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            if found := _find_timestamp(v):
                return found
    return None


def _first_timestamp(transcript: Path) -> str | None:
    try:
        with transcript.open() as f:
            for line in f:
                try:
                    rec = json.loads(line.strip())
                except json.JSONDecodeError:
                    continue
                if ts := _find_timestamp(rec):
                    return ts
    except OSError:
        pass
    return None


def print_session_time(sid: str) -> str:
    transcript = read_text(session_cache("transcript-path", sid))
    if not transcript or not Path(transcript).is_file():
        return ""
    ts = _first_timestamp(Path(transcript))
    start = iso_to_epoch(ts) if ts else None
    if start is None:
        return ""
    total = int(time.time()) - start
    if total < SESSION_TIME_MIN_SECS:
        return ""
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    text = f"{h}h {m}m" if h > 0 else f"{m}m" if m > 0 else f"{s}s"
    return shadow(f"{ICON_SESSION_TIME} {text}")


def print_rate_limit(sid: str) -> str:
    parts = _read_session_or_fallback("rate-limit-5h", sid).split()
    windows = []
    for label, i in (("5h", 0), ("7d", 2)):
        with contextlib.suppress(IndexError, ValueError):
            windows.append((int(parts[i]), label))
    if not windows:
        return ""
    worst = max(p for p, _ in windows)
    if worst < ATTENTION_PCT:
        return ""
    text = " ".join(f"{pct}%/{label}" for pct, label in windows)
    return _pct_tier(worst)(f"{ICON_SESSION} {text}")


def print_model(sid: str) -> str:
    name = _read_session_or_fallback("model", sid)
    return slate(f"{ICON_MODEL} {name}") if name else ""


def print_cost(sid: str) -> str:
    try:
        usd = float(read_text(session_cache("cost", sid)))
    except ValueError:
        return ""
    return _cost_tier(usd)(f"{ICON_COST} ${usd:.2f}") if usd > 0 else ""


def print_bg_tasks(sid: str) -> str:
    """`2 agents · 1 shell · 1 monitor` from the Stop hook's `bg-tasks` cell.

    No sid renders nothing: `session_cache` without one is an unkeyed path
    every session shares.
    """
    if not sid:
        return ""
    raw = read_text(session_cache("bg-tasks", sid))
    try:
        counts = [int(n) for n in raw.split()]
    except ValueError:
        return ""
    if len(counts) != 3:
        return ""
    parts = [
        f"{n} {noun}{'s' if n != 1 else ''}"
        for n, noun in zip(counts, ("agent", "shell", "monitor"), strict=True)
        if n > 0
    ]
    return shadow(f"{ICON_BG_TASKS} {' · '.join(parts)}") if parts else ""


def print_permission_mode(sid: str) -> str:
    label = _PERMISSION_MODE_LABELS.get(
        _read_session_or_fallback("permission-mode", sid)
    )
    return bold_orange(f"{ICON_PERMISSION_MODE} {label}") if label else ""


def print_repo(cwd) -> str:
    raw = read_text(cwd_cache("git-repo", cwd))
    if not raw:
        return ""
    icon = read_text(cwd_cache("git-repo-tag", cwd)) or ICON_REPO
    tint = CMUX_COLOR_ANSI.get(read_text(cwd_cache("git-repo-color", cwd)), slate)
    return f"{slate(icon)} {tint(raw)}"


def _count_segment(cwd, stem: str, icon: str, color) -> str:
    try:
        count = int(read_text(cwd_cache(stem, cwd)))
    except ValueError:
        return ""
    return color(f"{icon}{count}") if count > 0 else ""


def print_branch_identity(cwd) -> str:
    branch, _, ahead, _ = _git_state(cwd)
    if not branch:
        return ""
    parts = [slate(f"{ICON_BRANCH} {branch}")]
    if ahead > 0:
        parts.append(azure(f"{ICON_AHEAD_ORIGIN}{ahead}"))
    if seg := _count_segment(cwd, "base-ahead", ICON_AHEAD_BASE, azure):
        parts.append(seg)
    return " ".join(parts)


def print_worktree_status(cwd) -> str:
    branch, counts, _, behind = _git_state(cwd)
    if not branch:
        return ""
    parts = [
        color(f"{icon}{n}")
        for n, icon, color in (
            (counts.staged, ICON_STAGED, leaf),
            (counts.unstaged, ICON_UNSTAGED, amber),
            (counts.untracked, ICON_UNTRACKED, shadow),
            (behind, ICON_BEHIND_ORIGIN, orange),
        )
        if n > 0
    ]
    if stale := _count_segment(cwd, "base-distance", ICON_BEHIND_BASE, orange):
        parts.append(stale)
    return slate(POWERLINE_BRANCH) + " " + " ".join(parts) if parts else ""


def print_ticket(cwd) -> str:
    ticket = read_text(cwd_cache("pr-ticket", cwd)) or extract_ticket(
        cached_branch(cwd)
    )
    return bold_violet(f"{ICON_TICKET} {ticket}") if ticket else ""


def print_pr_state(cwd, branch: str | None = None) -> str:
    raw = _cell(cwd, "pr-state", branch)
    if not raw:
        return ""
    icon = _PR_STATE_ICON.get(raw, "")
    label = f"{icon} {raw}" if icon else raw
    color = _PR_STATE_COLOR.get(raw)
    return color(label) if color else label


def print_pr_num(cwd, branch: str | None = None) -> str:
    raw = _cell(cwd, "pr-num", branch)
    return "" if raw in ("", "0", "null") else slate(f"{ICON_PR_NUM} #{raw}")


def print_pr_comments(cwd, branch: str | None = None) -> str:
    if not (branch or cached_branch(cwd)):
        return ""
    try:
        count = int(read_text(cwd_cache("pr-comments", cwd)) or 0)
        total = int(read_text(cwd_cache("pr-comments-total", cwd)) or 0)
    except ValueError:
        return ""
    if count <= 0:
        return green(f"{ICON_PR_COMMENTS} 0/{total}") if total > 0 else ""
    return red(f"{ICON_PR_COMMENTS} {f'{count}/{total}' if total > count else count}")


def print_pr_checks(cwd, branch: str | None = None) -> str:
    glyph = _cell(cwd, "pr-checks", branch)
    return _PR_CHECKS_COLOR[glyph](glyph) if glyph in _PR_CHECKS_COLOR else glyph


def print_pr_title(cwd, branch: str | None = None) -> str:
    raw = _cell(cwd, "pr-title", branch)
    return italic_shadow(f"{ICON_PR_TITLE} {raw}") if raw else ""


def print_pr_muted(cwd, branch: str | None = None) -> str:
    return yellow(f"{ICON_PR_MUTED} muted") if _cell(cwd, "pr-muted", branch) else ""
