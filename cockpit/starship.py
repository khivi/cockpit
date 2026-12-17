"""starship field printers; every command exits 0 and prints nothing on failure.

Subcommands:
  context              — context window usage
  session-time         — session duration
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

def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 0
    cmd = argv[1]
    try:
        if cmd == "warm":
            warm_all()
            return 0
        if cmd in statusline_hidden():
            return 0
        printer = None
        if cmd == "context":
            printer = print_context
        if cmd == "session-time":
            printer = print_session_time
        if cmd == "rate-limit":
            printer = print_rate_limit
        if cmd == "model":
            printer = print_model
        if cmd == "cost":
            printer = print_cost
        if cmd == "permission-mode":
            printer = print_permission_mode
        if cmd == "repo":
            printer = print_repo
        if cmd == "branch-identity":
            printer = print_branch_identity
        if cmd == "worktree-status":
            printer = print_worktree_status
        if cmd == "ticket":
            printer = print_ticket
        if cmd == "pr-state":
            printer = print_pr_state
        if cmd == "pr-num":
            printer = print_pr_num
        if cmd == "pr-comments":
            printer = print_pr_comments
        if cmd == "pr-checks":
            printer = print_pr_checks
        if cmd == "pr-title":
            printer = print_pr_title
        if cmd == "pr-muted":
            printer = print_pr_muted
        if printer and (value := printer()):
            sys.stdout.write(value)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
