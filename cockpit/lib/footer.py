"""Footer field printers — readers of the flat cockpit-cache.

`cockpit mod footer` (the mod's band) calls one `print_<field>()` here per
field, which reads a single cache file from `lib.cache.FLAT_CACHE_DIR` and returns a short
string.

Cache layout + writers live in `lib.cache`. This module is reader-only —
the daemon owns every cell (its fast tick republishes the PR cells from
the per-PR JSON snapshots), so no renderer-side refresh fork exists.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path

from . import cache as _cache
from .cache import (
    cwd_cache,
    read_text,
    session_cache,
)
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
POWERLINE_BRANCH = ""  # nf-pl-branch separator (Nerd Font powerline)

# Statusline glyphs. One module-level constant per icon so a rename or palette
# refresh has a single touch point.
ICON_REPO = "📁"  # 📁 owning repo name
ICON_CONTEXT = "🧠"  # 🧠 context-usage gauge
ICON_SESSION = "⌛"  # ⌛ session 5h-bucket usage
ICON_BRANCH = "⎇"  # ⎇ current branch
ICON_AHEAD_ORIGIN = "↑"  # ↑ commits ahead of origin
ICON_AHEAD_BASE = "↗"  # ↗ commits ahead of base
ICON_BEHIND_ORIGIN = "↓"  # ↓ commits behind origin
ICON_BEHIND_BASE = "↻"  # ↻ rebase-staleness vs base
ICON_STAGED = "●"  # ● staged file count
ICON_UNSTAGED = "✎"  # ✎ unstaged modifications
ICON_UNTRACKED = "✚"  # ✚ untracked files
ICON_PERMISSION_MODE = "✎"  # ✎ permission-mode label (same glyph as unstaged)

# Claude Code's permission_mode values are camelCase; render them with the
# user-visible label they show in /config and the slash menu, hiding the
# `default` case so the pill is silent in normal use.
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
    "DRAFT": "📝",
    "OPEN": "🔵",
    "REVIEW_REQUIRED": "👀",
    "APPROVED": "✅",
    "CHANGES_REQUESTED": "🔴",
    "MERGED": "🟣",
    "CLOSED": "⛔",
}

ICON_PR_NUM = "🔗"
ICON_PR_TITLE = "📄"
ICON_PR_MUTED = "🔇"
ICON_PR_NUDGE = "🔔"  # 🔔 PR has an actionable, unmuted nudge condition (TUI only)
ICON_PR_REVIEW = "👓"  # 👓 a coworker's PR I'm reviewing (TUI only)
ICON_PR_COMMENTS = "💬"
ICON_MODEL = "🤖"  # 🤖 model name
ICON_SESSION_TIME = "⏱"  # ⏱ session duration
ICON_BG_TASKS = "⧗"  # ⧗ running background work
ICON_TICKET = "◫"  # ◫ ticket id
ICON_COST = "💰"  # 💰 running session spend in USD

_PR_CHECKS_COLOR: dict[str, Colorizer] = {
    "✓": green,
    "✗": red,
    "•": orange,
    "?": red,
}


# Where `_pct_tier` turns orange; context and rate-limit show only from here.
ATTENTION_PCT = 70


def _pct_tier(pct: int) -> Colorizer:
    if pct >= 100:
        return bold_crimson
    if pct >= 90:
        return crimson
    if pct >= ATTENTION_PCT:
        return orange
    return slate


def _cost_tier(usd: float) -> Colorizer:
    if usd >= 10.0:
        return bold_crimson
    if usd >= 5.0:
        return crimson
    if usd >= 2.0:
        return orange
    return slate


def _read_session_or_fallback(stem: str, sid: str) -> str:
    """Read `stem-<sid>` cache; if empty/missing and `sid` is set, fall
    back to the most recently modified `stem-*` cache.

    Claude Code's first usage events on a fresh session carry no rate
    limits yet, so
    without a fallback the session pills disappear for the first few
    seconds of every session.

    Only sound for values that aren't strictly per-session: `rate-limit-5h`
    is account-global (genuinely shared) and `model` is last-known-fine, so
    borrowing the most recent reading is honest and self-corrects once the
    new session's data arrives. Do NOT use this for a strictly per-session
    metric like context %: a fresh session is ~0%, so another session's
    number is wrong, not just stale (see `print_context`, which reads its
    own cache directly).
    """
    raw = read_text(session_cache(stem, sid))
    if raw or not sid:
        return raw
    try:
        candidates = [
            p
            for p in _cache.FLAT_CACHE_DIR.glob(f"{stem}-*")
            if p.is_file() and p.stat().st_size > 0
        ]
    except OSError:
        return ""
    if not candidates:
        return ""
    latest = max(candidates, key=lambda p: p.stat().st_mtime)
    return read_text(latest)


def cached_branch(cwd: os.PathLike[str] | str) -> str:
    """The daemon's `git-branch` cell for `cwd`; "" when not a repo or not yet written."""
    return read_text(cwd_cache("git-branch", cwd))


def _git_state(cwd: os.PathLike[str] | str) -> tuple[str, GitStatusCounts, int, int]:
    """Cached `(branch, status_counts, ahead_origin, behind_origin)` for `cwd`.

    Cell layout — written exclusively by the daemon (slow tick in
    `_write_pr_caches`, fast tick in `cockpit._fast_tick`, both via
    `cache.write_git_state_cache`):
      • `git-branch-<cwd-slug>` — branch name (or empty when not a repo)
      • `git-status-<cwd-slug>` — `"<staged> <unstaged> <untracked>"`
      • `git-sync-<cwd-slug>`   — `"<ahead_origin> <behind_origin>"`

    The renderer is strictly read-only — it never spawns a git subprocess.
    When the daemon hasn't yet populated a worktree's cells (first render
    of a brand-new worktree before the next tick), the footer renders
    blank for that worktree's git segments; the daemon's fast loop
    (`fast_poll_interval_seconds`, default 30s) catches up shortly.

    Empty `branch` cell means "not a repo" (daemon wrote empty after cwd
    left a repo); counts and sync zero out so callers
    (`print_branch_identity`, `print_worktree_status`, `print_ticket`) can
    short-circuit on `not branch`.
    """
    branch = read_text(cwd_cache("git-branch", cwd))
    if not branch:
        return "", GitStatusCounts(0, 0, 0), 0, 0
    counts = _parse_status_counts(read_text(cwd_cache("git-status", cwd)))
    ahead, behind = _parse_sync(read_text(cwd_cache("git-sync", cwd)))
    return branch, counts, ahead, behind


def _parse_status_counts(raw: str) -> GitStatusCounts:
    parts = raw.split()
    if len(parts) != 3:
        return GitStatusCounts(0, 0, 0)
    try:
        return GitStatusCounts(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return GitStatusCounts(0, 0, 0)


def _parse_sync(raw: str) -> tuple[int, int]:
    parts = raw.split()
    if len(parts) != 2:
        return 0, 0
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return 0, 0


# ── field printers ─────────────────────────────────────────────────────────


def print_context(sid: str) -> str:
    # No cross-session fallback (unlike rate-limit/model): context is strictly
    # per-session. A fresh session's first usage events carry no context,
    # leaving `context-<sid>` empty — and a fresh session is ~0%, so borrowing
    # another session's number is wrong, not just stale. Stay hidden until
    # Claude Code reports this session's own context.
    raw = read_text(session_cache("context", sid))
    if not raw:
        return ""
    parts = raw.split()
    if len(parts) != 2:
        return ""
    pct_s, limit_s = parts
    try:
        pct = int(pct_s)
        limit = int(limit_s)
    except ValueError:
        return ""
    if limit <= 0:
        return ""
    if limit >= 1_000_000:
        ceiling = "1M"
    elif limit >= 1_000:
        ceiling = f"{limit // 1000}k"
    else:
        ceiling = str(limit)
    if pct < ATTENTION_PCT:
        return ""
    return _pct_tier(pct)(f"{ICON_CONTEXT} {pct}%/{ceiling}")


def print_session_time(sid: str) -> str:
    transcript = read_text(session_cache("transcript-path", sid))
    if not transcript:
        return ""
    transcript_path = Path(transcript)
    if not transcript_path.is_file():
        return ""
    first_ts = _first_timestamp(transcript_path)
    if not first_ts:
        return ""
    start_epoch = iso_to_epoch(first_ts)
    if start_epoch is None:
        return ""
    total = int(time.time()) - start_epoch
    if total < SESSION_TIME_MIN_SECS:
        return ""
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    text = f"{h}h {m}m" if h > 0 else f"{m}m" if m > 0 else f"{s}s"
    return shadow(f"{ICON_SESSION_TIME} {text}")


def _first_timestamp(transcript: Path) -> str | None:
    """Return the first `timestamp` field encountered in the transcript JSONL.

    Streams line by line — transcripts can be megabytes. Matches the
    historical `jq -rs 'map(.. | objects | .timestamp? // empty) | first'`
    behavior to a useful approximation (top-level `.timestamp` on each
    record, which is where Claude Code puts it).
    """
    try:
        with transcript.open() as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = _find_first_timestamp(rec)
                if ts:
                    return ts
    except OSError:
        return None
    return None


def _find_first_timestamp(obj) -> str | None:
    if isinstance(obj, dict):
        ts = obj.get("timestamp")
        if isinstance(ts, str) and ts:
            return ts
        for v in obj.values():
            found = _find_first_timestamp(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_first_timestamp(v)
            if found:
                return found
    return None


def print_rate_limit(sid: str) -> str:
    raw = _read_session_or_fallback("rate-limit-5h", sid)
    if not raw:
        return ""
    parts = raw.split()
    windows = []
    for label, i in (("5h", 0), ("7d", 2)):
        with contextlib.suppress(IndexError, ValueError):
            windows.append((int(parts[i]), label))
    if not windows:
        return ""
    worst = max(pct for pct, _ in windows)
    if worst < ATTENTION_PCT:
        return ""
    text = " ".join(f"{pct}%/{label}" for pct, label in windows)
    return _pct_tier(worst)(f"{ICON_SESSION} {text}")


def print_model(sid: str) -> str:
    name = _read_session_or_fallback("model", sid)
    return slate(f"{ICON_MODEL} {name}") if name else ""


def print_cost(sid: str) -> str:
    # No cross-session fallback (unlike context/rate-limit): a dollar amount
    # borrowed from an unrelated session would misreport *this* session's
    # spend. Stay hidden until this session reports its own cost.
    raw = read_text(session_cache("cost", sid))
    if not raw:
        return ""
    try:
        usd = float(raw)
    except ValueError:
        return ""
    if usd <= 0:
        return ""
    return _cost_tier(usd)(f"{ICON_COST} ${usd:.2f}")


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
    raw = _read_session_or_fallback("permission-mode", sid)
    if not raw:
        return ""
    label = _PERMISSION_MODE_LABELS.get(raw)
    if not label:
        return ""
    return bold_orange(f"{ICON_PERMISSION_MODE} {label}")


def print_repo(cwd: os.PathLike[str] | str) -> str:
    """`<tag> <repo>` — the owning repo name, so a session shows which repo it's in.

    The icon is the repo's `sidebar_tag` (`git-repo-tag` cell), else 📁. The
    name takes the repo's `sidebar_color` tint (`git-repo-color` cell), the
    same one the TUI uses, else slate.

    Reads the daemon-written `git-repo-<cwd-slug>` cell (see
    `cache.write_git_state_cache`). Empty when the cell is unset (cold start
    before the first tick, or a repo with no configured name).
    """
    raw = read_text(cwd_cache("git-repo", cwd))
    if not raw:
        return ""
    icon = read_text(cwd_cache("git-repo-tag", cwd)) or ICON_REPO
    tint = CMUX_COLOR_ANSI.get(read_text(cwd_cache("git-repo-color", cwd)), slate)
    return f"{slate(icon)} {tint(raw)}"


def print_branch_identity(cwd: os.PathLike[str] | str) -> str:
    """`⎇ <branch>[ ↑A][ ↗N]` — branch + ahead-of-origin + ahead-of-base.

    Empty when not in a git repo. Inter-segment spacing belongs to TOML;
    this emits only its own content.
    """
    branch, _, ahead, _ = _git_state(cwd)
    if not branch:
        return ""
    parts = [slate(f"{ICON_BRANCH} {branch}")]
    if ahead > 0:
        parts.append(azure(f"{ICON_AHEAD_ORIGIN}{ahead}"))
    ahead_base = _base_ahead_segment(cwd)
    if ahead_base:
        parts.append(ahead_base)
    return " ".join(parts)


def print_worktree_status(cwd: os.PathLike[str] | str) -> str:
    """`<sep> [●S] [✎M] [✚U] [↓B] [↻N]` — working-tree + sync state.

    Empty (the empty string, not the separator alone) when nothing to show,
    so the calling TOML segment's `format = "(   $output)"` collapses to
    nothing. The leading powerline-branch separator pins this segment
    visually to the preceding `[custom.branch_identity]` segment.
    """
    branch, counts, _, behind = _git_state(cwd)
    if not branch:
        return ""
    parts: list[str] = []
    if counts.staged > 0:
        parts.append(leaf(f"{ICON_STAGED}{counts.staged}"))
    if counts.unstaged > 0:
        parts.append(amber(f"{ICON_UNSTAGED}{counts.unstaged}"))
    if counts.untracked > 0:
        parts.append(shadow(f"{ICON_UNTRACKED}{counts.untracked}"))
    if behind > 0:
        parts.append(orange(f"{ICON_BEHIND_ORIGIN}{behind}"))
    stale = _base_distance_segment(cwd)
    if stale:
        parts.append(stale)
    if not parts:
        return ""
    return slate(POWERLINE_BRANCH) + " " + " ".join(parts)


def _base_distance_segment(cwd: os.PathLike[str] | str) -> str:
    raw = read_text(cwd_cache("base-distance", cwd))
    if not raw:
        return ""
    try:
        count = int(raw)
    except ValueError:
        return ""
    if count <= 0:
        return ""
    return orange(f"{ICON_BEHIND_BASE}{count}")


def _base_ahead_segment(cwd: os.PathLike[str] | str) -> str:
    raw = read_text(cwd_cache("base-ahead", cwd))
    if not raw:
        return ""
    try:
        count = int(raw)
    except ValueError:
        return ""
    if count <= 0:
        return ""
    return azure(f"{ICON_AHEAD_BASE}{count}")


def print_ticket(cwd: os.PathLike[str] | str) -> str:
    # Prefer the daemon-written `pr-ticket` cell — the delivered ticket id from
    # the PR footer, resolved per provider (Linear/Jira/GitHub/Trello). Fall
    # back to the Linear branch-slug regex when the cell is empty (no PR yet, or
    # an unaligned footer) so a `pe-4608-` branch still shows its id pre-PR.
    # A Trello codename branch carries no id, so it stays blank until aligned.
    branch = cached_branch(cwd)
    ticket = read_text(cwd_cache("pr-ticket", cwd)) or extract_ticket(branch)
    return bold_violet(f"{ICON_TICKET} {ticket}") if ticket else ""


def print_pr_state(cwd: os.PathLike[str] | str, branch: str | None = None) -> str:
    branch = branch or cached_branch(cwd)
    if not branch:
        return ""
    raw = read_text(cwd_cache("pr-state", cwd))
    if not raw:
        return ""
    icon = _PR_STATE_ICON.get(raw, "")
    label = f"{icon} {raw}" if icon else raw
    color = _PR_STATE_COLOR.get(raw)
    if not color:
        return label
    return color(label)


def print_pr_num(cwd: os.PathLike[str] | str, branch: str | None = None) -> str:
    branch = branch or cached_branch(cwd)
    if not branch:
        return ""
    raw = read_text(cwd_cache("pr-num", cwd))
    if not raw or raw in ("0", "null"):
        return ""
    return slate(f"{ICON_PR_NUM} #{raw}")


def print_pr_comments(cwd: os.PathLike[str] | str, branch: str | None = None) -> str:
    branch = branch or cached_branch(cwd)
    if not branch:
        return ""
    raw = read_text(cwd_cache("pr-comments", cwd))
    total_raw = read_text(cwd_cache("pr-comments-total", cwd))
    try:
        count = int(raw or 0)
        total = int(total_raw or 0)
    except ValueError:
        return ""
    if count <= 0:
        if total <= 0:
            return ""
        return green(f"{ICON_PR_COMMENTS} 0/{total}")
    label = f"{count}/{total}" if total > count else str(count)
    return red(f"{ICON_PR_COMMENTS} {label}")


def print_pr_checks(cwd: os.PathLike[str] | str, branch: str | None = None) -> str:
    branch = branch or cached_branch(cwd)
    if not branch:
        return ""
    glyph = read_text(cwd_cache("pr-checks", cwd))
    if not glyph:
        return ""
    color = _PR_CHECKS_COLOR.get(glyph)
    if not color:
        return glyph
    return color(glyph)


def print_pr_title(cwd: os.PathLike[str] | str, branch: str | None = None) -> str:
    branch = branch or cached_branch(cwd)
    if not branch:
        return ""
    raw = read_text(cwd_cache("pr-title", cwd))
    if not raw:
        return ""
    return italic_shadow(f"{ICON_PR_TITLE} {raw}")


def print_pr_muted(cwd: os.PathLike[str] | str, branch: str | None = None) -> str:
    """Render the daemon's mute snapshot. Reader-only — see write_pr_cache."""
    branch = branch or cached_branch(cwd)
    if not branch:
        return ""
    raw = read_text(cwd_cache("pr-muted", cwd))
    if not raw:
        return ""
    return yellow(f"{ICON_PR_MUTED} muted")
