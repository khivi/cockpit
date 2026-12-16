"""Single teardown sequence: re-check blockers, close workspace, remove worktree, delete branch and PR caches.

Workspace close must precede worktree removal, or a live session is stranded in a deleted cwd.
"""

from __future__ import annotations

import sys
from pathlib import Path

from cockpit.lib import action_log
from cockpit.lib.cache import delete_pr_caches_for_branch, find_pr_payload
from cockpit.lib.cmux import cmux_close_workspace_best_effort
from cockpit.lib.colors import dim
from cockpit.lib.gh import fetch_pr_state_for_branch
from cockpit.lib.git import (
    checkout_branch,
    commits_only_local,
    count_dirty,
    count_unlanded,
    delete_local_branch,
    ff_default_branch_worktrees,
    is_ancestor,
    local_commits_past,
    log_ff_advances,
    origin_head_branch,
    remove_worktree,
    worktrees,
)
from cockpit.lib.log_format import verb
from cockpit.lib.teardown_types import TeardownRequest

__all__ = ["TeardownRequest", "probe_blockers", "resolve_pr_state", "teardown", "worktree_state_blockers"]


def _warn(msg: str) -> None:
    print(f"  warn: {msg}", file=sys.stderr, flush=True)


def worktree_state_blockers(
    worktree_path: Path | None,
    *,
    branch: str | None = None,
    is_mine: bool = True,
    pr_merged: bool = False,
    is_primary: bool = False,
) -> list[str]:
    """Dirty (always hard) and unlanded-commit checks.

    The unlanded check is skipped when the PR merged (squash merges defeat it) and for a
    workspace-only close of a primary checkout. Someone else's branch only counts local-only commits.
    """
    blockers: list[str] = []
    if worktree_path is None or not worktree_path.is_dir():
        return blockers
    dirty = count_dirty(worktree_path, strict=True)
    if dirty is None:
        blockers.append("could not verify commit state")
    elif dirty > 0:
        blockers.append(f"{dirty} uncommitted file(s)")
    if pr_merged or is_primary:
        return blockers
    if not is_mine and branch:
        unlanded = commits_only_local(worktree_path, branch)
    else:
        unlanded = count_unlanded(worktree_path, branch)
    if unlanded > 0:
        blockers.append(f"{unlanded} unlanded commit(s)")
    elif unlanded == -1:
        blockers.append("could not verify commit state")
    return blockers


def _merge_landed_here(worktree_path: Path | None, head: str) -> bool:
    if worktree_path is None or not worktree_path.is_dir():
        return True
    if not head or not is_ancestor(worktree_path, head):
        return False
    return local_commits_past(worktree_path, head) == 0


def resolve_pr_state(
    worktree_path: Path | None, branch: str | None, repo_name: str | None
) -> tuple[str, int | None]:
    """Newest PR's (state, number): cache first, then one live lookup (which wins) unless cached MERGED."""
    payload = find_pr_payload(branch, repo_name=repo_name) if branch is not None and repo_name is not None else None
    state = str(payload.get("state", "")).upper() if payload else ""
    number = payload.get("number") if payload else None
    head = str(payload.get("headRefOid") or "") if payload else ""
    if state != "MERGED" and branch and worktree_path is not None and worktree_path.is_dir():
        live = fetch_pr_state_for_branch(branch, worktree_path)
        if live and (live_state := str(live.get("state", "")).upper()):
            state, number, head = live_state, live.get("number", number), str(live.get("headRefOid") or "")
    if state == "MERGED" and not _merge_landed_here(worktree_path, head):
        return "", number
    return state, number


def probe_blockers(
    worktree_path: Path | None,
    branch: str | None,
    repo_name: str | None,
    *,
    is_mine: bool = True,
    is_primary: bool = False,
) -> list[str]:
    state, number = resolve_pr_state(worktree_path, branch, repo_name)
    blockers = worktree_state_blockers(
        worktree_path, branch=branch, is_mine=is_mine, pr_merged=state == "MERGED", is_primary=is_primary
    )
    if state == "OPEN" and number is not None:
        blockers.append(f"PR #{number} is OPEN")
    return blockers


def teardown(req: TeardownRequest, *, dry: bool = False) -> tuple[bool, list[str]]:
    ok, blockers = _teardown(req, dry=dry)
    if not dry:
        action_log.record(
            "teardown",
            actor="daemon",
            ref=req.ref,
            cwd=str(req.worktree_path) if req.worktree_path else None,
            detail={
                "branch": req.branch,
                "worktree": req.worktree_path is not None,
                "outcome": "ok" if ok else "refused",
                "blockers": blockers,
            },
        )
    return ok, blockers


def _teardown(req: TeardownRequest, *, dry: bool = False) -> tuple[bool, list[str]]:
    """On ok=False nothing was changed. A primary checkout (worktree == repo) is never removed: on its
    default branch it is a workspace-only close; on a feature branch the branch is checked out away and deleted."""
    label = req.name or req.ref
    wt, repo = req.worktree_path, req.repo_path
    is_primary = wt is not None and repo is not None and wt.resolve() == repo.resolve()
    default = origin_head_branch(repo) if repo is not None else None
    if not req.forced:
        blockers = probe_blockers(
            wt,
            req.branch,
            req.repo_name,
            is_mine=req.is_mine,
            is_primary=is_primary and (default is None or req.branch == default),
        )
        if blockers:
            return False, blockers
    elif wt is not None and wt.is_dir():
        # Re-read at removal time: the enqueue-time check can be stale.
        dirty = count_dirty(wt, strict=True)
        if dirty is None:
            return False, ["could not verify commit state"]
        if dirty > 0:
            return False, [f"{dirty} uncommitted file(s)"]

    detail = f"branch={req.branch}" if req.branch else f"cwd={wt}"
    print(f"  {verb('[dry] teardown' if dry else 'teardown')} {label} ({req.ref})  {dim(detail)}", flush=True)
    if dry:
        return True, []

    if not cmux_close_workspace_best_effort(req.ref):
        _warn(f"could not close workspace {req.ref}")
        return False, [f"could not close workspace {req.ref}"]

    if not is_primary and wt is not None and wt.exists() and repo is not None:
        ok, err = remove_worktree(repo, wt, force=req.forced)
        if not ok:
            _warn(f"git worktree remove failed for {wt}: {err}")
            return False, [f"git worktree remove failed: {err}"]

    if req.delete_branch and req.branch is not None and repo is not None and default is not None and req.branch != default:
        checked_out = True
        if is_primary:
            # git refuses `branch -D` of the checked-out branch; soft-fail leaves it for a retry.
            checked_out, err_c = checkout_branch(repo, default)
            if not checked_out:
                _warn(f"git checkout {default} failed, leaving {req.branch}: {err_c}")
        if checked_out:
            ok_b, err_b = delete_local_branch(repo, req.branch)
            if not ok_b:
                _warn(f"git branch -D {req.branch} failed: {err_b}")

    if req.branch is not None and req.repo_name is not None:
        delete_pr_caches_for_branch(req.repo_name, req.branch)
    if repo is not None:
        log_ff_advances(ff_default_branch_worktrees(repo, worktrees(repo)))
    return True, []
