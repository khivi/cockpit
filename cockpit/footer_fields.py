"""The footer field table behind `cockpit mod footer`: one field's text by name."""

from __future__ import annotations

import os
from collections.abc import Callable

from cockpit.lib.footer import (
    print_bg_tasks,
    print_branch_identity,
    print_context,
    print_cost,
    print_model,
    print_permission_mode,
    print_pr_checks,
    print_pr_comments,
    print_pr_muted,
    print_pr_num,
    print_pr_state,
    print_pr_title,
    print_rate_limit,
    print_repo,
    print_session_time,
    print_ticket,
    print_worktree_status,
)

FIELDS: dict[str, Callable[..., str]] = {
    "context": print_context,
    "session-time": print_session_time,
    "bg-tasks": print_bg_tasks,
    "rate-limit": print_rate_limit,
    "model": print_model,
    "cost": print_cost,
    "permission-mode": print_permission_mode,
    "repo": print_repo,
    "branch-identity": print_branch_identity,
    "worktree-status": print_worktree_status,
    "ticket": print_ticket,
    "pr-state": print_pr_state,
    "pr-num": print_pr_num,
    "pr-comments": print_pr_comments,
    "pr-checks": print_pr_checks,
    "pr-title": print_pr_title,
    "pr-muted": print_pr_muted,
}


SESSION_FIELDS = frozenset(
    {
        "model",
        "context",
        "rate-limit",
        "session-time",
        "cost",
        "bg-tasks",
        "permission-mode",
    }
)

# The old cship two-line footer: session state first, the PR's line second.
LINE1_FIELDS = (
    "model",
    "context",
    "rate-limit",
    "repo",
    "branch-identity",
    "worktree-status",
    "permission-mode",
    "cost",
    "session-time",
    "bg-tasks",
)
LINE2_FIELDS = (
    "ticket",
    "pr-state",
    "pr-num",
    "pr-comments",
    "pr-checks",
    "pr-muted",
    "pr-title",
)
SHORT_FIELDS = ("branch-identity", "pr-num", "pr-checks")


def field(
    name: str,
    hidden: set[str],
    sid: str,
    cwd: str | os.PathLike[str],
) -> str:
    """The field's text, or "" when hidden by `statusline_hide`, unknown, or failing.

    `sid` keys the session fields and `cwd` the worktree ones; each is ignored by the other kind.
    """
    printer = FIELDS.get(name)
    if printer is None or name in hidden:
        return ""
    try:
        return printer(sid) if name in SESSION_FIELDS else printer(cwd)
    except Exception:
        return ""
