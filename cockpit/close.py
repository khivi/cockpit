"""`cockpit close` — queue a worktree + workspace teardown for the daemon.

The CLI sibling of the TUI's `c`/`C` row actions (`cockpit/tui/app.py`
`_close_worktree`). Both resolve the same `(state, blockers)` and write the
same durable `TeardownRequest` marker the daemon drains through
`orchestrators.teardown` — the single teardown code path shared with
autoclose-on-merge and orphan reaping. This entry point exists so a Claude
session parked *inside* a worktree can close it without reaching for the TUI:
`cockpit close` with no query targets the cwd's worktree.

Gating mirrors the TUI exactly:

  - Hard blockers (`worktree_state_blockers`: dirty / unlanded) refuse even
    under `--force` — close never discards local work.
  - The open-PR blocker is *soft*: `--force` overrides it (and lets you close a
    teammate's pushed-but-unmerged PR worktree). An out-of-band squash/rebase
    merge is recognized via `resolve_pr_state` (cache first, one live `gh`
    fallback), so a merged PR isn't false-flagged as unlanded.

Like the TUI's `c`/`C` close keys, this **requires a running daemon**: the
request is enqueued durably and the daemon is SIGUSR1-kicked. If no daemon is
up, the marker stays queued (drained on the next `cockpit watch` start, within
`STALE_SECONDS`) and the command reports that — it never runs teardown inline,
so it can't dual-run with a real daemon and a transient failure stays durable.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from cockpit.lib.cmux import CmuxUnavailable, workspace_cwds, workspace_names
from cockpit.lib.config import load_config
from cockpit.lib.daemon_signal import await_verdict, enqueue, kick_running
from cockpit.lib.gh import repo_nwo
from cockpit.lib.git import Worktree, current_branch, origin_head_branch, worktrees
from cockpit.lib.ports import close_warning
from cockpit.lib.teardown_types import TeardownRequest
from cockpit.orchestrators.teardown import resolve_pr_state, worktree_state_blockers


def _configured_repos() -> list[dict]:
    return [
        r
        for r in load_config().get("repos", [])
        if Path(os.path.expanduser(r["path"])).is_dir()
    ]


def _resolve_target(query: str | None) -> tuple[dict, Worktree] | None:
    """Re-reads `git worktree list` per repo; no query means the cwd's worktree."""
    target: Path | None
    if query is None:
        target = Path.cwd().resolve()
    else:
        path = Path(os.path.expanduser(query)).resolve()
        target = path if path.is_dir() else None
    names = {query.lstrip("#")} if query else set()
    for repo in _configured_repos():
        try:
            wts = worktrees(
                Path(os.path.expanduser(repo["path"])), repo.get("branch_prefix", "")
            )
        except (RuntimeError, OSError):
            continue
        for wt in wts:
            wt_path = wt.path.resolve()
            if query is None:
                if target is not None and (
                    target == wt_path or target.is_relative_to(wt_path)
                ):
                    return repo, wt
            elif target == wt_path or names & {wt.branch, wt.label, wt.short}:
                return repo, wt
    return None


def _workspace_ref(wt: Worktree) -> str | None:
    # include_self: close usually runs inside the worktree being torn down.
    try:
        cwds = workspace_cwds(include_self=True)
    except CmuxUnavailable:
        return None
    target = wt.path.resolve()
    return next((ref for ref, p in cwds.items() if p.resolve() == target), None)


def _workspace_name(ref: str | None) -> str:
    if ref is None:
        return ""
    try:
        return workspace_names().get(ref, "")
    except CmuxUnavailable:
        return ""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cockpit close",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "query",
        nargs="?",
        metavar="branch|slug|path",
        help="Worktree to close by branch, label, dir basename, or path "
        "(default: the worktree at the current directory).",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Override the soft open-PR refusal (and close a teammate's pushed "
        "PR worktree). Never overrides uncommitted/unlanded work.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Report blockers and the resolved target without enqueuing.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    resolved = _resolve_target(args.query)
    if resolved is None:
        print(
            f"cockpit close: no configured worktree at {args.query or str(Path.cwd())!r}",
            file=sys.stderr,
        )
        return 1
    repo, wt = resolved

    repo_dir = Path(os.path.expanduser(repo["path"]))
    # The PR cache is keyed by git owner/name, not the config label.
    try:
        repo_name = "/".join(repo_nwo(repo_dir))
    except RuntimeError:
        repo_name = repo_dir.name
    prefix = repo.get("branch_prefix", "")
    branch = wt.branch or current_branch(wt.path)
    is_mine = branch.startswith(prefix) if (prefix and branch) else True
    label = wt.label or wt.short

    state, pr_number = resolve_pr_state(wt.path, branch, repo_name)
    merged = state == "MERGED"

    # A primary checkout parked on its default branch is a workspace-only close;
    # on a feature branch it is a branch teardown and the unlanded guard stands.
    default_branch = origin_head_branch(repo_dir)
    on_default = default_branch is None or branch == default_branch
    hard = worktree_state_blockers(
        wt.path,
        branch=branch,
        is_mine=is_mine,
        pr_merged=merged,
        is_primary=wt.is_primary and on_default,
    )
    if hard:
        print(
            f"close refused {label}: "
            + "; ".join(hard)
            + " — commit/push/merge first (--force does not override this)",
            file=sys.stderr,
        )
        return 1
    if not args.force and state == "OPEN" and pr_number is not None:
        print(
            f"close refused {label}: PR #{pr_number} is OPEN — pass --force to close anyway",
            file=sys.stderr,
        )
        return 1

    ref = _workspace_ref(wt)
    req = TeardownRequest(
        ref=ref or branch or wt.short,
        name=_workspace_name(ref),
        worktree_path=wt.path,
        branch=branch,
        repo_path=repo_dir,
        repo_name=repo_name,
        forced=args.force,
        is_mine=is_mine,
        delete_branch=merged or (wt.is_primary and not on_default),
    )
    if warning := close_warning(wt.path):
        print(f"warn: {label}: {warning}", file=sys.stderr)
    if args.dry_run:
        print(f"close OK (dry-run) {label}: would queue teardown of {wt.path}")
        return 0

    force = "force-" if args.force else ""
    enqueue(req)
    if not kick_running(quiet=True):
        print(
            f"queued {force}close: {label} — "
            "no daemon running; start `cockpit watch` to drain the request.",
            file=sys.stderr,
        )
        return 0
    print(f"queued {force}close: {label} — daemon kicked")
    verdict = await_verdict(req)
    if verdict is None:
        print(
            f"no verdict yet for {label} — the daemon logs it in watch.log",
            file=sys.stderr,
        )
        return 0
    if not verdict["ok"]:
        print(
            f"close refused {label}: " + "; ".join(verdict["blockers"]), file=sys.stderr
        )
        return 1
    print(f"closed {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
