"""starship dispatcher: `cockpit/starship.py <field>` prints one statusline field; `warm` prewarms PR cells.

Always exits 0 and prints nothing on failure: the statusline must never crash Claude Code.
"""

from __future__ import annotations

import sys

from cockpit.lib import starship as S
from cockpit.lib.cache import warm_all
from cockpit.lib.config import statusline_hidden

_FIELDS = {
    "context": S.print_context,
    "session-time": S.print_session_time,
    "rate-limit": S.print_rate_limit,
    "model": S.print_model,
    "cost": S.print_cost,
    "permission-mode": S.print_permission_mode,
    "repo": S.print_repo,
    "branch-identity": S.print_branch_identity,
    "worktree-status": S.print_worktree_status,
    "ticket": S.print_ticket,
    "pr-state": S.print_pr_state,
    "pr-num": S.print_pr_num,
    "pr-comments": S.print_pr_comments,
    "pr-checks": S.print_pr_checks,
    "pr-title": S.print_pr_title,
    "pr-muted": S.print_pr_muted,
}


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return 0
    cmd = argv[1]
    try:
        if cmd == "warm":
            warm_all()
        elif cmd in _FIELDS and cmd not in statusline_hidden():
            value = _FIELDS[cmd]()
            if value:
                sys.stdout.write(value)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
