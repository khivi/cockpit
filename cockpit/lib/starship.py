"""starship field printers: read-only readers of the flat cockpit cache (the daemon writes every cell)."""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

from . import cache as _cache
from .cache import cwd_cache, read_text, session_cache
from .claude import iso_to_epoch
from .colors import (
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
ICON_PR_NUDGE = "\U0001f514"  # TUI only
ICON_PR_COMMENTS = "\U0001f4ac"
ICON_COST = "\U0001f4b0"

# Claude Code reports camelCase modes; `default` is deliberately absent so the pill stays silent.
_PERMISSION_MODE_LABELS = {"plan": "plan", "acceptEdits": "accept-edits", "bypassPermissions": "bypass"}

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


def _tier(value: float, steps: tuple[tuple[float, Colorizer], ...]) -> Colorizer:
    return next((c for limit, c in steps if value >= limit), slate)


def _pct_tier(pct: int) -> Colorizer:
    return _tier(pct, ((100, bold_crimson), (90, crimson), (70, orange)))


def _cost_tier(usd: float) -> Colorizer:
    return _tier(usd, ((10.0, bold_crimson), (5.0, crimson), (2.0, orange)))


def _sid(sid: str | None) -> str | None:
    return sid or os.environ.get("CSHIP_SESSION_ID") or None


def _read_session_or_fallback(stem: str, sid: str | None) -> str:
    """Fall back to the newest `stem-*` cache when this session has none yet.

    Only for values that aren't per-session (rate limit, model); context and cost must not borrow.
    """
    raw = read_text(session_cache(stem, sid))
    if raw or not sid:
        return raw
    try:
        found = [p for p in _cache.FLAT_CACHE_DIR.glob(f"{stem}-*") if p.is_file() and p.stat().st_size > 0]
        return read_text(max(found, key=lambda p: p.stat().st_mtime)) if found else ""
    except OSError:
        return ""


def _ints(raw: str, n: int) -> list[int] | None:
    parts = raw.split()
    try:
        return [int(p) for p in parts] if len(parts) == n else None
    except ValueError:
        return None


def _git_state(cwd: os.PathLike[str] | str) -> tuple[str, GitStatusCounts, int, int]:
    """(branch, status counts, ahead, behind) from the daemon's cells; empty branch = not a repo."""
    branch = read_text(cwd_cache("git-branch", cwd))
    if not branch:
        return "", GitStatusCounts(0, 0, 0), 0, 0
    counts = _ints(read_text(cwd_cache("git-status", cwd)), 3) or [0, 0, 0]
    ahead, behind = _ints(read_text(cwd_cache("git-sync", cwd)), 2) or [0, 0]
    return branch, GitStatusCounts(*counts), ahead, behind


def _branch() -> str:
    return _git_state(Path.cwd())[0]


def _cell(name: str, branch: str | None = None, *, need_branch: bool = True) -> str:
    if need_branch and not (branch or _branch()):
        return ""
    return read_text(cwd_cache(name, Path.cwd()))


def print_context(sid: str | None = None) -> str:
    parts = read_text(session_cache("context", _sid(sid))).split()
    if len(parts) != 2:
        return ""
    try:
        pct, limit = int(parts[0]), int(parts[1])
    except ValueError:
        return ""
    if limit <= 0:
        return ""
    ceiling = "1M" if limit >= 1_000_000 else f"{limit // 1000}k" if limit >= 1_000 else str(limit)
    return _pct_tier(pct)(f"{ICON_CONTEXT} {pct}%/{ceiling}")


def _find_first_timestamp(obj) -> str | None:
    if isinstance(obj, dict):
        ts = obj.get("timestamp")
        if isinstance(ts, str) and ts:
            return ts
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            if found := _find_first_timestamp(v):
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
                if ts := _find_first_timestamp(rec):
                    return ts
    except OSError:
        pass
    return None


def print_session_time(sid: str | None = None) -> str:
    transcript = read_text(session_cache("transcript-path", _sid(sid)))
    if not transcript or not Path(transcript).is_file():
        return ""
    first_ts = _first_timestamp(Path(transcript))
    start = iso_to_epoch(first_ts) if first_ts else None
    if start is None:
        return ""
    total = int(time.time()) - start
    if total < SESSION_TIME_MIN_SECS:
        return ""
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m}m" if h > 0 else f"{m}m" if m > 0 else f"{s}s"


def print_rate_limit(sid: str | None = None) -> str:
    parts = _read_session_or_fallback("rate-limit-5h", _sid(sid)).split()
    windows = []
    for label, i in (("5h", 0), ("7d", 2)):
        with contextlib.suppress(IndexError, ValueError):
            windows.append((int(parts[i]), label))
    if not windows:
        return ""
    text = " ".join(f"{pct}%/{label}" for pct, label in windows)
    return _pct_tier(max(p for p, _ in windows))(f"{ICON_SESSION} {text}")


def print_model(sid: str | None = None) -> str:
    return _read_session_or_fallback("model", _sid(sid))


def print_cost(sid: str | None = None) -> str:
    try:
        usd = float(read_text(session_cache("cost", _sid(sid))))
    except ValueError:
        return ""
    return _cost_tier(usd)(f"{ICON_COST} ${usd:.2f}") if usd > 0 else ""


def print_permission_mode(sid: str | None = None) -> str:
    label = _PERMISSION_MODE_LABELS.get(_read_session_or_fallback("permission-mode", _sid(sid)))
    return f"{ICON_PERMISSION_MODE} {label}" if label else ""


def print_repo() -> str:
    raw = _cell("git-repo", need_branch=False)
    if not raw:
        return ""
    icon = _cell("git-repo-tag", need_branch=False) or ICON_REPO
    return slate(f"{icon} {raw}")


def _count_segment(name: str, icon: str, color: Colorizer) -> str:
    try:
        count = int(_cell(name, need_branch=False))
    except ValueError:
        return ""
    return color(f"{icon}{count}") if count > 0 else ""


def print_branch_identity() -> str:
    branch, _, ahead, _ = _git_state(Path.cwd())
    if not branch:
        return ""
    parts = [slate(f"{ICON_BRANCH} {branch}")]
    if ahead > 0:
        parts.append(azure(f"{ICON_AHEAD_ORIGIN}{ahead}"))
    if seg := _count_segment("base-ahead", ICON_AHEAD_BASE, azure):
        parts.append(seg)
    return " ".join(parts)


def print_worktree_status() -> str:
    branch, counts, _, behind = _git_state(Path.cwd())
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
    if stale := _count_segment("base-distance", ICON_BEHIND_BASE, orange):
        parts.append(stale)
    # Empty (not the bare separator) when nothing to show, so the TOML segment collapses.
    return slate(POWERLINE_BRANCH) + " " + " ".join(parts) if parts else ""


def print_ticket() -> str:
    # The pr-ticket cell is provider-resolved; the Linear branch regex covers pre-PR branches.
    return _cell("pr-ticket", need_branch=False) or extract_ticket(_branch())


def print_pr_state(branch: str | None = None) -> str:
    raw = _cell("pr-state", branch)
    icon = _PR_STATE_ICON.get(raw, "")
    label = f"{icon} {raw}" if icon else raw
    color = _PR_STATE_COLOR.get(raw)
    return color(label) if raw and color else label


def print_pr_num(branch: str | None = None) -> str:
    raw = _cell("pr-num", branch)
    return "" if raw in ("", "0", "null") else f"{ICON_PR_NUM} #{raw}"


def print_pr_comments(branch: str | None = None) -> str:
    if not (branch or _branch()):
        return ""
    try:
        count = int(_cell("pr-comments", need_branch=False) or 0)
        total = int(_cell("pr-comments-total", need_branch=False) or 0)
    except ValueError:
        return ""
    if count <= 0:
        return green(f"{ICON_PR_COMMENTS} 0/{total}") if total > 0 else ""
    return red(f"{ICON_PR_COMMENTS} {f'{count}/{total}' if total > count else count}")


def print_pr_checks(branch: str | None = None) -> str:
    glyph = _cell("pr-checks", branch)
    color = _PR_CHECKS_COLOR.get(glyph)
    return color(glyph) if color else glyph


def print_pr_title(branch: str | None = None) -> str:
    raw = _cell("pr-title", branch)
    return f"{ICON_PR_TITLE} {raw}" if raw else ""


def print_pr_muted(branch: str | None = None) -> str:
    return yellow(f"{ICON_PR_MUTED} muted") if _cell("pr-muted", branch) else ""
