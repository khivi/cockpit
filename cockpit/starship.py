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

_FIELDS = (
    "context",
    "session-time",
    "rate-limit",
    "model",
    "cost",
    "permission-mode",
    "repo",
    "branch-identity",
    "worktree-status",
    "ticket",
    "pr-state",
    "pr-num",
    "pr-comments",
    "pr-checks",
    "pr-title",
    "pr-muted",
)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 0
    cmd = argv[1]
    try:
        if cmd == "warm":
            warm_all()
        elif cmd in _FIELDS and cmd not in statusline_hidden():
            # Looked up at call time so the printers stay patchable on this module.
            if value := globals()["print_" + cmd.replace("-", "_")]():
                sys.stdout.write(value)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
