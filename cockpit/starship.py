"""starship field printers; every command exits 0 and prints nothing on failure.

Subcommands:
  context              — context window usage
  session-time         — session duration
  bg-tasks             — running background agents, shells, monitors
  rate-limit           — 5h usage
  model                — model name
  cost                 — session spend
  permission-mode      — permission mode
  repo                 — repo name
  branch-identity      — branch and ahead counts
  worktree-status      — worktree dirtiness and staleness
  ticket               — ticket id
  pr-state             — PR state
  pr-num               — PR number
  pr-comments          — review threads
  pr-checks            — CI glyph
  pr-title             — PR title
  pr-muted             — muted nudges
  warm                 — prewarm caches
"""

from __future__ import annotations

import sys

from cockpit.lib.cache import warm_all
from cockpit.lib.config import statusline_hidden
from cockpit.lib.starship import (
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


def _emit(value: str) -> int:
    if value:
        sys.stdout.write(value)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 0
    cmd = argv[1]
    try:
        if cmd != "warm" and cmd in statusline_hidden():
            return 0
        if cmd == "context":
            return _emit(print_context())
        if cmd == "session-time":
            return _emit(print_session_time())
        if cmd == "bg-tasks":
            return _emit(print_bg_tasks())
        if cmd == "rate-limit":
            return _emit(print_rate_limit())
        if cmd == "model":
            return _emit(print_model())
        if cmd == "cost":
            return _emit(print_cost())
        if cmd == "permission-mode":
            return _emit(print_permission_mode())
        if cmd == "repo":
            return _emit(print_repo())
        if cmd == "branch-identity":
            return _emit(print_branch_identity())
        if cmd == "worktree-status":
            return _emit(print_worktree_status())
        if cmd == "ticket":
            return _emit(print_ticket())
        if cmd == "pr-state":
            return _emit(print_pr_state())
        if cmd == "pr-num":
            return _emit(print_pr_num())
        if cmd == "pr-comments":
            return _emit(print_pr_comments())
        if cmd == "pr-checks":
            return _emit(print_pr_checks())
        if cmd == "pr-title":
            return _emit(print_pr_title())
        if cmd == "pr-muted":
            return _emit(print_pr_muted())
        if cmd == "warm":
            warm_all()
    except Exception:
        # statusline must never crash Claude Code
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
