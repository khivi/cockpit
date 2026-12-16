"""starship dispatcher: prints one statusline field, or prewarms PR cells.

Subcommands:
  context              — field
  session-time         — field
  rate-limit           — field
  model                — field
  cost                 — field
  permission-mode      — field
  repo                 — field
  branch-identity      — field
  worktree-status      — field
  ticket               — field
  pr-state             — field
  pr-num               — field
  pr-comments          — field
  pr-checks            — field
  pr-title             — field
  pr-muted             — field
  warm                 — synchronous prewarm

Always exits 0, printing nothing on failure: the statusline must never crash Claude Code.
"""

from __future__ import annotations

import sys

from cockpit.lib import starship as S
from cockpit.lib.cache import warm_all
from cockpit.lib.config import statusline_hidden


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
            return _emit(S.print_context())
        if cmd == "session-time":
            return _emit(S.print_session_time())
        if cmd == "rate-limit":
            return _emit(S.print_rate_limit())
        if cmd == "model":
            return _emit(S.print_model())
        if cmd == "cost":
            return _emit(S.print_cost())
        if cmd == "permission-mode":
            return _emit(S.print_permission_mode())
        if cmd == "repo":
            return _emit(S.print_repo())
        if cmd == "branch-identity":
            return _emit(S.print_branch_identity())
        if cmd == "worktree-status":
            return _emit(S.print_worktree_status())
        if cmd == "ticket":
            return _emit(S.print_ticket())
        if cmd == "pr-state":
            return _emit(S.print_pr_state())
        if cmd == "pr-num":
            return _emit(S.print_pr_num())
        if cmd == "pr-comments":
            return _emit(S.print_pr_comments())
        if cmd == "pr-checks":
            return _emit(S.print_pr_checks())
        if cmd == "pr-title":
            return _emit(S.print_pr_title())
        if cmd == "pr-muted":
            return _emit(S.print_pr_muted())
        if cmd == "warm":
            warm_all()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
