from __future__ import annotations

import functools
import hashlib
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import IO, cast

import cockpit.lib.daemon_signal as daemon_signal
from cockpit.lib import action_log, brief, transcript
from cockpit.lib.cache import (
    clear_pr_flat_cells,
    drop_bare_name_pr_caches,
    find_pr_payload,
    load_pr_payloads,
    load_pr_payloads_by_branch,
    load_ticket_inboxes,
    muted_payload,
    prune_closed_pr_caches,
    prune_superseded_pr_caches,
    snoozed_payload,
    ticket_display,
    ticket_pill_id,
    write_base_ahead,
    write_base_distance,
    write_git_state_cache,
    write_pr_cache,
    write_worktree_pr_cache,
)
from cockpit.lib.cmux import (
    DELIVER_ID_ENV,
    ORANGE,
    ORPHAN_ICON,
    ORPHAN_KEY,
    REVIEW_GROUP_ICON,
    SNOOZE_GROUP_ICON,
    STACK_GROUP_ICON,
    CmuxUnavailable,
    WorkspaceGroup,
    add_to_workspace_group,
    apply_color,
    apply_devdone_pill,
    apply_lock_pill,
    apply_pills,
    apply_stale_pill,
    apply_wip_pill,
    clear_pr_pills,
    close_gone_cwd_workspaces,
    cmux,
    cmux_close_workspace_best_effort,
    create_workspace_group,
    deliver_followup,
    find_cockpit_workspaces,
    is_cockpit_anchor,
    launch_deliver_id,
    lift_loose_workspaces,
    list_workspace_groups,
    mod_missing_for_spawn,
    move_workspace_group_to_end,
    nudge_if_idle,
    owned_refs,
    read_workspace_groups,
    remove_from_workspace_group,
    rename_group_anchor,
    rename_workspace_group,
    rename_workspace_if_needed,
    rest_skip_reason,
    set_session_color,
    spawn_orphan_workspace,
    spawn_pr_workspace,
    spawn_workspace,
    split_for_launch,
    status_pills,
    ungroup_workspaces,
    workspace_is_idle,
    workspace_names,
    workspace_state,
)
from cockpit.lib.colors import (
    CMUX_COLOR_ANSI,
    Colorizer,
    blue,
    bold,
    cyan,
    dim,
    green,
    yellow,
)
from cockpit.lib.config import (
    COCKPIT_HOME,
    REPO_TAG_TOKEN,
    auto_prompt,
    base_remote,
    credential_env_names,
    deny_tools,
    ensure_state_dirs,
    jira_api_token,
    jira_email,
    jira_merge_done,
    jira_site_url,
    linear_api_key,
    linear_merge_done,
    linear_team_keys,
    review_command,
    review_external,
    self_approval_only,
    stable_python,
    ticket_close_on_merge,
    trello_api_key,
    trello_api_token,
    trello_merge_done,
    update_branch_method,
    update_stale_branches,
)
from cockpit.lib.constants import MAIN_BRANCHES
from cockpit.lib.gh import (
    COLLABORATOR_ASSOCIATIONS,
    PR,
    OpenPRHead,
    branch_dismisses_stale_reviews,
    fetch_merged_branches,
    fetch_wake_snapshot,
    head_is_foreign,
    is_dependabot,
    list_open_pr_heads,
    list_relevant_prs,
    repo_identity,
    self_user_for_host,
    update_pull_request_branch,
)
from cockpit.lib.git import (
    Worktree,
    ahead_of_base,
    behind_of_base,
    branch_commits_ahead,
    delete_local_branch,
    fetch,
    fetch_missing_commit,
    ff_default_branch_worktrees,
    has_remote_branch,
    has_unique_commits,
    head_contained_in,
    is_ancestor,
    list_local_branches,
    log_ff_advances,
    origin_head_branch,
    origin_host,
    prune_worktrees,
    resync_to_origin,
    tag_workspace_name,
    worktree_age_seconds,
    worktrees,
    worktrees_basic,
)
from cockpit.lib.github_issues import (
    close_issue,
    fetch_issue,
)
from cockpit.lib.github_issues import (
    viewer_login as github_viewer_login,
)
from cockpit.lib.hidden import load_hidden
from cockpit.lib.issue_color import issue_color
from cockpit.lib.jira import (
    fetch_issue_meta as jira_fetch_issue_meta,
)
from cockpit.lib.jira import (
    fetch_myself as jira_fetch_myself,
)
from cockpit.lib.jira import (
    transition_issue as jira_transition_issue,
)
from cockpit.lib.linear import (
    fetch_team_states,
    fetch_ticket_meta,
    fetch_viewer_id,
    update_ticket_state,
)
from cockpit.lib.log_format import verb
from cockpit.lib.nudges import NudgePref, pref_key, save_pref, wake_signature
from cockpit.lib.nudges import load_pref as _load_nudge_pref
from cockpit.lib.pills import ci_glyph
from cockpit.lib.prompts import claude_command
from cockpit.lib.stacks import find_stacks
from cockpit.lib.tickets import TicketProvider, provider_for
from cockpit.lib.tool import has_workspace_backend, is_cmux
from cockpit.lib.trello import (
    fetch_card_meta as trello_fetch_card_meta,
)
from cockpit.lib.trello import (
    fetch_myself as trello_fetch_myself,
)
from cockpit.lib.trello import (
    move_card as trello_move_card,
)
from cockpit.orchestrators.spawn_failures import SpawnFailures
from cockpit.orchestrators.spawn_failures import publish as publish_spawn_failures
from cockpit.orchestrators.teardown import TeardownRequest, teardown
from cockpit.orchestrators.ticket_inbox import TicketInbox
from cockpit.orchestrators.ticket_inbox import active_ids as active_ticket_ids
from cockpit.orchestrators.ticket_inbox import publish as publish_ticket_inbox

# Effectively unbounded: `fetch_merged_branches` clamps it to the epoch and caps the pages.
_DEEP_MERGED_CUTOFF_DAYS = 36500
_DEVDONE_TITLE_MAX = (
    15  # max chars of the single-ticket devdone= pill label, "…" included
)

# Author-mode text, safe because `PR.nudge_issue` limits nudges to my own PRs.
# Keys must cover gh.ACTIONABLE_ISSUES (`test_nudge_desc_covers_every_actionable_issue`).
_NUDGE_DESC = {
    "comments": lambda pr: f"{pr.unaddressed} unresolved review thread(s) — reply or push fixes",
    "ci": lambda pr: f"CI is failing ({pr.ci}) — run `gh pr checks {pr.number}` and address it",
    "conflicts": lambda _pr: "merge conflicts vs base — rebase and force-push",
}


def _nudge_text(pr: PR) -> str:
    desc = _NUDGE_DESC.get(pr.display_issue)
    detail = desc(pr) if desc else f"needs attention ({pr.display_issue})"
    return f"PR #{pr.number}: {detail}."


def _cache_only() -> bool:
    return not is_cmux()


def maybe_nudge(
    ref: str, message: str, dry: bool, tag: str, *, pref_key: str | None = None
) -> bool:
    snippet = message if len(message) <= 60 else message[:57] + "..."

    def _report() -> None:
        print(
            f"  {verb('nudged', color=yellow)} {tag} → {ref}  {dim(snippet)}",
            flush=True,
        )

    return nudge_if_idle(
        ref, message, dry=dry, tag=tag, pref_key=pref_key, on_delivered=_report
    )


def _ttl_seconds(explicit: float | None, cycles: int, cfg: dict) -> float:
    if explicit is not None:
        return float(explicit)
    return cycles * float(cfg.get("slow_poll_interval_seconds", 300))


def _linear_state_ttl_seconds(cfg: dict) -> float:
    return _ttl_seconds(cfg.get("linear_state_ttl_seconds"), 3, cfg)


def _linear_identity_ttl_seconds(cfg: dict) -> float:
    return _ttl_seconds(cfg.get("linear_identity_ttl_seconds"), 12, cfg)


def _provider(ctx: RepoCycle) -> TicketProvider | None:
    return provider_for(ctx.cfg, ctx.repo_entry)


def _provider_call(
    ctx: RepoCycle,
    method: Callable[[TicketProvider], Callable[..., dict[str, str | None]]],
    ids: list[str],
) -> dict[str, str | None]:
    provider = _provider(ctx)
    if provider is None:
        return {}
    return method(provider)(
        ids,
        repo_nwo=f"{ctx.owner}/{ctx.name}",
        repo_dir=str(ctx.repo_path),
        cfg=ctx.cfg,
        repo_entry=ctx.repo_entry,
    )


def _ticket_footer_ids(ctx: RepoCycle, pr: PR) -> list[str]:
    provider = _provider(ctx)
    if provider is None:
        return []
    return provider.parse_footers(pr.body, f"{ctx.owner}/{ctx.name}")


def _decide_linear_refetch(ctx: RepoCycle, pr: PR, now: float) -> tuple[str, object]:
    """("skip", None) no provider; ("carry", block) prior block still valid; ("build", ids) refetch."""
    if _provider(ctx) is None:
        return "skip", None
    ids = _ticket_footer_ids(ctx, pr)
    prior_block = (ctx.pr_payloads.get(pr.branch) or {}).get("ticket")
    if prior_block:
        prior_ids = [t.get("id") for t in prior_block.get("tickets", [])]
        fresh = now - float(
            prior_block.get("fetched_at", 0)
        ) < _linear_state_ttl_seconds(ctx.cfg)
        # a block without a `provider` key predates the rename and must be rebuilt
        if prior_ids == ids and fresh and "provider" in prior_block:
            return "carry", prior_block
    return "build", ids


def _prefetch_linear_blocks(ctx: RepoCycle) -> None:
    now = time.time()
    builds: list[tuple[str, list[str]]] = []
    due: set[str] = set()
    for pr in ctx.prs:
        outcome, data = _decide_linear_refetch(ctx, pr, now)
        if outcome == "carry":
            ctx.linear_blocks[pr.branch] = data  # type: ignore[assignment]
        elif outcome == "build":
            ids: list[str] = data  # type: ignore[assignment]
            builds.append((pr.branch, ids))
            due.update(ids)
        else:
            ctx.linear_blocks[pr.branch] = None
    if builds:
        states: dict[str, str | None] = {}
        titles: dict[str, str | None] = {}
        if due:
            # Sequential: each fetch is one HTTP call per ticket on Trello and Jira, and
            # overlapping them doubles the burst against a per-account rate limit.
            states = _provider_call(ctx, lambda p: p.fetch_states, sorted(due))
            titles = _provider_call(ctx, lambda p: p.fetch_titles, sorted(due))
        provider = _provider(ctx)
        for branch, ids in builds:
            ctx.linear_blocks[branch] = {
                "tickets": [
                    {"id": tid, "state": states.get(tid), "title": titles.get(tid)}
                    for tid in ids
                ],
                "fetched_at": now,
                "provider": provider.name if provider else "",
            }
    for pr in ctx.prs:
        _stamp_ticket_urls(ctx, pr)
        _stamp_ticket_done(ctx, pr)


def _stamp_ticket_urls(ctx: RepoCycle, pr: PR) -> None:
    # Runs on carried blocks too; `url` is written even when None so a stale link can't outlive its footer.
    provider = _provider(ctx)
    block = ctx.linear_blocks.get(pr.branch)
    if provider is None or not block:
        return
    for ticket in block.get("tickets") or []:
        ticket["url"] = provider.ticket_url(
            str(ticket.get("id") or ""),
            repo_nwo=f"{ctx.owner}/{ctx.name}",
            repo_dir=str(ctx.repo_path),
            pr_number=pr.number,
            body=pr.body or "",
        )


def _stamp_ticket_done(ctx: RepoCycle, pr: PR) -> None:
    """Mark each delivered ticket `done` = "dev", "merge" or None against the
    repo's resolved `dev_done` / `merge_done`, so the TUI's state column can tell
    a configured state from a name match without reading config. Always written,
    including None, on carried blocks too — the `_stamp_ticket_urls` rule. Dev
    wins a tie, matching the `devdone=` pill."""
    provider = _provider(ctx)
    block = ctx.linear_blocks.get(pr.branch)
    if provider is None or not block:
        return
    dev = provider.dev_done_value(ctx.cfg, ctx.repo_entry).casefold()
    merge = {v.casefold() for v in provider.done_values(ctx.cfg, ctx.repo_entry)} - {
        dev
    }
    for ticket in block.get("tickets") or []:
        state = (ticket.get("state") or "").casefold()
        if state and state == dev:
            ticket["done"] = "dev"
        elif state and state in merge:
            ticket["done"] = "merge"
        else:
            ticket["done"] = None


def _track_dev_done(ctx: RepoCycle, ref: str, block: dict | None) -> None:
    if ctx.dry:
        return
    provider = _provider(ctx)
    if provider is None:
        return
    tickets = (block or {}).get("tickets") or []
    if not tickets:
        apply_devdone_pill(ref, None)
        return
    target = provider.dev_done_value(ctx.cfg, ctx.repo_entry).casefold()
    done = [t for t in tickets if (t.get("state") or "").casefold() == target]
    if len(done) != len(tickets):
        apply_devdone_pill(ref, None)
        return
    if len(tickets) == 1:
        label = ticket_display(tickets[0], provider.name, max_len=_DEVDONE_TITLE_MAX)
    else:
        label = f"{len(done)}/{len(tickets)}"
    apply_devdone_pill(ref, label)


def match_worktrees(
    prs: list[PR], wts: list[Worktree], self_user: str
) -> tuple[list[tuple[PR, Worktree]], list[PR]]:
    pr_by_branch = {pr.branch: pr for pr in prs}
    wt_by_branch = {w.branch: w for w in wts}
    matched: list[tuple[PR, Worktree]] = []
    skipped_self: list[PR] = []
    for pr in prs:
        if pr.author != self_user:
            continue
        wt = wt_by_branch.get(pr.branch)
        if wt is None:
            skipped_self.append(pr)
        else:
            matched.append((pr, wt))
    for wt in wts:
        pr_opt = pr_by_branch.get(wt.branch)
        if pr_opt is None or pr_opt.author == self_user:
            continue
        matched.append((pr_opt, wt))
    return matched, skipped_self


def _resolve_wt(
    ref: str,
    ws_name: str,
    cwds: dict[str, Path],
    wt_by_path: dict[Path, Worktree],
    wt_by_name: dict[str, Worktree],
) -> Worktree | None:
    cwd = cwds.get(ref)
    if cwd is not None and (wt := wt_by_path.get(cwd.resolve())) is not None:
        return wt
    return wt_by_name.get(ws_name)


def _orphan_snapshot(
    wt: Worktree, behind_base: int
) -> tuple[frozenset[tuple[str, str]], str]:
    stale_tag = f" stale ↻{behind_base}" if behind_base > 0 else ""
    tag = f"orphan{' wip' if wt.dirty else ''}{stale_tag}"
    snap = frozenset(
        [
            ("orphan", ORPHAN_ICON),
            ("wip", str(wt.dirty_count) if wt.dirty else ""),
            ("stale", str(behind_base) if behind_base > 0 else ""),
            ("lock", "1" if wt.locked else ""),
        ]
    )
    return snap, tag


def _is_post_merge_stale(wt: Worktree, merged_branches: dict[str, str]) -> bool:
    # reachability, not commit count: False once the branch name is reused for new work
    merged_head = merged_branches.get(wt.branch)
    return merged_head is not None and _holds_merged_work(wt.path, merged_head)


def _holds_merged_work(path: Path, merged_head: str) -> bool:
    # a review worktree that never pulled later pushes is behind the merge head; a reused branch is neither
    return is_ancestor(path, merged_head) or head_contained_in(path, merged_head)


def _is_reused_branch_merge(wt: Worktree | None, pr: PR) -> bool:
    """Merged/closed PR whose head the worktree has since moved past (branch reused)."""
    if wt is None or not pr.head_oid:
        return False
    if str(pr.state).upper() not in ("MERGED", "CLOSED"):
        return False
    return not _holds_merged_work(wt.path, pr.head_oid)


def _is_orphan_main_sibling(wt: Worktree) -> bool:
    # unlanded == -1 means git failed: unknown, don't sweep
    return wt.dirty_count <= 0 and wt.unlanded == 0


def _workspace_ref_for_path(wt_path: Path, cwds: dict[str, Path]) -> str | None:
    target = wt_path.resolve()
    for ref, cwd in cwds.items():
        if cwd.resolve() == target:
            return ref
    return None


def _teardown_worktree(
    wt: Worktree,
    cwds: dict[str, Path],
    repo_path: Path,
    repo_name: str,
    *,
    dry: bool,
    delete_branch: bool = False,
) -> None:
    ref = _workspace_ref_for_path(wt.path, cwds) or wt.workspace_name
    teardown(
        TeardownRequest(
            ref=ref,
            name=wt.short,
            worktree_path=wt.path,
            branch=wt.branch,
            repo_path=repo_path,
            repo_name=repo_name,
            forced=True,
            delete_branch=delete_branch,
        ),
        dry=dry,
    )


def _cached_linear_identity[T](
    ctx: RepoCycle, key: str, fetch: Callable[[], T | None]
) -> T | None:
    # Only truthy results are cached, so a transient failure retries next tick.
    now = time.time()
    entry = ctx.pill_state.get(key)
    if isinstance(entry, dict) and (
        now - float(entry.get("ts", 0))
    ) < _linear_identity_ttl_seconds(ctx.cfg):
        return cast("T | None", entry.get("value"))
    value = fetch()
    if value:
        ctx.pill_state[key] = {"value": value, "ts": now}
    return value


def _secret_fingerprint(*parts: str) -> str:
    # fingerprints the resolved credential (not the env var name) so per-org keys get separate cache slots
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:12]


def _cached_viewer_id(ctx: RepoCycle, api_key: str) -> str | None:
    return _cached_linear_identity(
        ctx,
        f"linear-viewer:{_secret_fingerprint(api_key)}",
        lambda: fetch_viewer_id(api_key=api_key),
    )


def _cached_team_states(ctx: RepoCycle, team_id: str, api_key: str) -> dict | None:
    return _cached_linear_identity(
        ctx,
        f"linear-team-states:{team_id}",
        lambda: fetch_team_states(team_id, api_key=api_key),
    )


def _cached_github_viewer(ctx: RepoCycle) -> str | None:
    return _cached_linear_identity(
        ctx, "github-viewer", lambda: github_viewer_login(repo_dir=str(ctx.repo_path))
    )


def _cached_jira_viewer(
    ctx: RepoCycle, site: str, email: str, token: str
) -> str | None:
    return _cached_linear_identity(
        ctx,
        f"jira-viewer:{_secret_fingerprint(token, site, email)}",
        lambda: jira_fetch_myself(site_url=site, email=email, token=token),
    )


def _cached_trello_viewer(ctx: RepoCycle, key: str, token: str) -> str | None:
    return _cached_linear_identity(
        ctx,
        f"trello-viewer:{_secret_fingerprint(key, token)}",
        lambda: trello_fetch_myself(key=key, token=token),
    )


def _update_branch_candidates(ctx: RepoCycle) -> list[tuple[PR, Worktree | None]]:
    # only quiescent PRs (approved or snoozed): nobody is mid-turn on the branch
    by_branch = {branch: wt for branch, (_pr, wt) in ctx.tracked.items()}
    out: list[tuple[PR, Worktree | None]] = []
    for pr in ctx.prs:
        pref = ctx.prefs.get(pr.number)
        if pr.review_decision != "APPROVED" and not (pref and pref.snoozed):
            continue
        out.append((pr, by_branch.get(pr.branch)))
    return out


def _update_stale_branches(ctx: RepoCycle) -> None:
    if ctx.dry or not update_stale_branches(ctx.cfg, ctx.repo_entry):
        return
    method = update_branch_method(ctx.cfg, ctx.repo_entry)
    repo_dir = str(ctx.repo_path)
    nwo = f"{ctx.owner}/{ctx.name}"
    dismissal: dict[str, bool] = {}
    for pr, wt in _update_branch_candidates(ctx):
        # keyed by head oid: a new push is a new question
        marker = f"update-branch:{ctx.owner}/{ctx.name}:{pr.number}:{pr.head_oid}"
        if ctx.pill_state.get(marker):
            continue
        dismisses: bool | None = None
        if pr.review_decision == "APPROVED" and pr.base:
            if pr.base not in dismissal:
                ruleset = branch_dismisses_stale_reviews(
                    nwo, pr.base, repo_dir=repo_dir, host=ctx.host
                )
                # fails closed: an unanswered query must not risk discarding an approval
                dismissal[pr.base] = True if ruleset is None else ruleset
            dismisses = pr.dismisses_stale_reviews or dismissal[pr.base]
        reason = pr.update_branch_skip_reason(dismisses=dismisses)
        if reason:
            if pr.stale_vs_base:
                print(
                    f"  {verb('update-branch', color=yellow)} "
                    f"#{pr.number} skipped {dim(f'({reason})')}",
                    flush=True,
                )
                ctx.pill_state[marker] = True
            continue
        prior_head = pr.head_oid or ""
        ctx.pill_state[marker] = True
        ok, detail = update_pull_request_branch(
            pr.node_id, prior_head, method=method, repo_dir=repo_dir, host=ctx.host
        )
        if not ok:
            ctx.pill_state.pop(marker, None)
            print(
                f"  {verb('update-branch', color=yellow)} #{pr.number}: "
                f"{detail or 'failed'} — will retry",
                flush=True,
            )
            continue
        print(
            f"  {verb('update-branch')} #{pr.number} {method.lower()}d onto {pr.base or 'base'}",
            flush=True,
        )
        _sync_updated_worktree(wt, pr, prior_head, method)


def _sync_updated_worktree(
    wt: Worktree | None, pr: PR, prior_head: str, method: str
) -> None:
    # only REBASE rewrites the head; MERGE fast-forwards on its own
    if method != "REBASE" or wt is None:
        return
    if resync_to_origin(wt.path, pr.branch, expected_head=prior_head):
        print(f"    {dim(f'resynced {wt.short} to origin/{pr.branch}')}", flush=True)
    else:
        print(
            f"    {verb('update-branch', color=yellow)} {wt.short} "
            f"{dim('diverged — local changes, resync by hand')}",
            flush=True,
        )


def _transition_merged_tickets(ctx: RepoCycle) -> None:
    if ctx.dry or not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    provider = _provider(ctx)
    writer = _MERGE_WRITERS.get(provider.name) if provider else None
    if writer:
        writer(ctx)


def _merged_candidates(ctx: RepoCycle) -> Iterator[tuple[Worktree, str, str]]:
    """Yield (worktree, ticket id, marker) for unevaluated delivered tickets of merged worktrees."""
    for wt in ctx.wts:
        if wt.is_primary or wt.branch in MAIN_BRANCHES:
            continue
        if not _is_post_merge_stale(wt, ctx.merged_branches):
            continue
        payload = find_pr_payload(wt.branch, ctx.key)
        for entry in ((payload or {}).get("ticket") or {}).get("tickets") or []:
            tid = entry.get("id")
            marker = f"merged-done:{ctx.owner}/{ctx.name}:{tid}"
            if tid and not ctx.pill_state.get(marker):
                yield wt, tid, marker


def _merge_writer(
    ctx: RepoCycle,
    viewer_of: Callable[[], str | None],
    evaluate: Callable[[str, str, Worktree, str], tuple[bool, str, str] | None],
) -> None:
    """Shared done-on-merge loop. `viewer_of()` resolves my identity lazily (falsy: write nothing,
    no marker, retry next tick); `evaluate(tid, viewer, wt, marker)` returns None to skip, else
    (ok, success line, failure line) after attempting the write."""
    viewer = None
    resolved = False
    for wt, tid, marker in _merged_candidates(ctx):
        if not resolved:
            viewer = viewer_of()
            resolved = True
        if not viewer:
            continue
        out = evaluate(tid, viewer, wt, marker)
        if out is None:
            continue
        ok, good, bad = out
        if ok:
            print(good, flush=True)
        else:
            ctx.pill_state.pop(marker, None)
            print(bad, flush=True)


def _transition_merged_linear(ctx: RepoCycle) -> None:
    api_key = linear_api_key(ctx.cfg, ctx.repo_entry)
    if not linear_team_keys(ctx.cfg, ctx.repo_entry) or not api_key:
        return
    target = linear_merge_done(ctx.cfg, ctx.repo_entry)
    target_cf = target.casefold()

    def evaluate(tid, viewer_id, wt, marker):
        meta = fetch_ticket_meta(tid, api_key=api_key)
        if not meta:
            return None
        ctx.pill_state[marker] = True
        if meta.get("assignee_id") != viewer_id:
            return None
        if (meta.get("state") or "").casefold() == target_cf or meta.get(
            "type"
        ) == "canceled":
            return None
        team_id = meta.get("team_id")
        if not team_id:
            return None
        state_id = (_cached_team_states(ctx, team_id, api_key) or {}).get(target_cf)
        if not state_id:
            print(
                f"  {verb('linear', color=yellow)} {dim(tid)}: "
                f"target state {target!r} not found for its team — skipped",
                flush=True,
            )
            return None
        return (
            update_ticket_state(meta["id"], state_id, api_key=api_key),
            f"  {verb('linear')} {tid} → {target} {dim(f'(merged {wt.short})')}",
            f"  {verb('linear', color=yellow)} {dim(tid)}: transition to {target!r} failed — will retry",
        )

    _merge_writer(ctx, lambda: _cached_viewer_id(ctx, api_key), evaluate)


def _transition_merged_github(ctx: RepoCycle) -> None:
    nwo = f"{ctx.owner}/{ctx.name}"
    repo_dir = str(ctx.repo_path)

    def evaluate(ref, viewer, wt, marker):
        issue = fetch_issue(ref, repo_nwo=nwo, repo_dir=repo_dir)
        if not issue:
            return None
        ctx.pill_state[marker] = True
        if (
            viewer not in (issue.get("assignees") or [])
            or issue.get("state") == "closed"
        ):
            return None
        return (
            close_issue(ref, repo_nwo=nwo, repo_dir=repo_dir),
            f"  {verb('github')} {ref} closed {dim(f'(merged {wt.short})')}",
            f"  {verb('github', color=yellow)} {dim(ref)}: close failed — will retry",
        )

    _merge_writer(ctx, lambda: _cached_github_viewer(ctx), evaluate)


def _transition_merged_jira(ctx: RepoCycle) -> None:
    site = jira_site_url(ctx.cfg, ctx.repo_entry)
    email = jira_email(ctx.cfg, ctx.repo_entry)
    token = jira_api_token(ctx.cfg, ctx.repo_entry)
    if not site or not email or not token:
        return
    target = jira_merge_done(ctx.cfg, ctx.repo_entry)

    def evaluate(key, viewer, wt, marker):
        meta = jira_fetch_issue_meta(key, site_url=site, email=email, token=token)
        if not meta:
            return None
        ctx.pill_state[marker] = True
        if (
            meta.get("assignee_id") != viewer
            or (meta.get("status") or "").casefold() == target.casefold()
        ):
            return None
        return (
            jira_transition_issue(key, target, site_url=site, email=email, token=token),
            f"  {verb('jira')} {key} → {target} {dim(f'(merged {wt.short})')}",
            f"  {verb('jira', color=yellow)} {dim(key)}: transition to {target!r} failed — will retry",
        )

    _merge_writer(ctx, lambda: _cached_jira_viewer(ctx, site, email, token), evaluate)


def _transition_merged_trello(ctx: RepoCycle) -> None:
    target = trello_merge_done(ctx.cfg, ctx.repo_entry)
    api_key = trello_api_key(ctx.cfg, ctx.repo_entry)
    api_token = trello_api_token(ctx.cfg, ctx.repo_entry)
    if not target or not api_key or not api_token:
        return

    def evaluate(ref, viewer, wt, marker):
        meta = trello_fetch_card_meta(ref, key=api_key, token=api_token)
        if not meta:
            return None
        ctx.pill_state[marker] = True
        if (
            viewer not in (meta.get("members") or [])
            or (meta.get("list") or "").casefold() == target.casefold()
        ):
            return None
        return (
            trello_move_card(ref, target, key=api_key, token=api_token),
            f"  {verb('trello')} {ref} → {target} {dim(f'(merged {wt.short})')}",
            f"  {verb('trello', color=yellow)} {dim(ref)}: move to {target!r} failed — will retry",
        )

    _merge_writer(ctx, lambda: _cached_trello_viewer(ctx, api_key, api_token), evaluate)


# Writers need the RepoCycle, so they stay here keyed by `TicketProvider.name`; lib cannot import them.
_MERGE_WRITERS: dict[str, Callable[[RepoCycle], None]] = {
    "linear": _transition_merged_linear,
    "github": _transition_merged_github,
    "jira": _transition_merged_jira,
    "trello": _transition_merged_trello,
}


def _maybe_autoclose(
    repo_path: Path,
    repo_name: str,
    wts: list[Worktree],
    merged_branches: dict[str, str],
    cwds: dict[str, Path],
    *,
    prs: list[PR] | None = None,
    dry: bool,
) -> None:
    # A merged PR is the only trigger that reaches teardown here.
    def skip(why: str, wt: Worktree) -> None:
        print(f"  {verb('autoclose')} {dim(f'{why} {wt.short}')}", flush=True)

    pr_by_branch = {pr.branch: pr for pr in (prs or [])}
    for wt in wts:
        if wt.is_primary:
            continue
        if wt.branch in MAIN_BRANCHES:
            if _is_orphan_main_sibling(wt) and not wt.locked:
                _teardown_worktree(wt, cwds, repo_path, repo_name, dry=dry)
            elif wt.dirty_count > 0 and not dry:
                # no other refresh path covers main-branch siblings: explain why it is kept
                ref = _workspace_ref_for_path(wt.path, cwds)
                if ref is not None:
                    apply_wip_pill(ref, wt.dirty_count)
            continue
        if not _is_post_merge_stale(wt, merged_branches):
            continue
        # the open-PR devdone pill is moot now and nothing else would clear it
        merged_ref = _workspace_ref_for_path(wt.path, cwds)
        if merged_ref is not None and not dry:
            apply_devdone_pill(merged_ref, None)
        if wt.dirty_count > 0:
            print(
                f"  {verb('autoclose')} {dim(f'skipped (uncommitted) {wt.short}')} "
                f"{dim(f'({wt.dirty_count} dirty)')}",
                flush=True,
            )
            continue
        if wt.locked:
            print(
                f"  {verb('autoclose')} {dim(f'skipped (locked) {wt.short}')}",
                flush=True,
            )
            continue
        pr = pr_by_branch.get(wt.branch)
        if pr is not None and pr.state == "OPEN":
            # reused branch: tearing down would loop against _spawn_missing_workspaces
            skip(f"skipped (PR #{pr.number} open)", wt)
            continue
        if pr is not None:
            reasons: list[str] = []
            if pr.is_draft:
                reasons.append("draft")
            if pr.ci not in ("passed", "none", "unknown", ""):
                reasons.append(f"ci={pr.ci}")
            if pr.unaddressed > 0:
                reasons.append(f"{pr.unaddressed} unaddressed")
            if reasons:
                skip(f"skipped ({', '.join(reasons)})", wt)
                continue
        # only a definite busy verdict defers; shell-only workspaces read "not at rest" forever
        busy = rest_skip_reason(merged_ref) if merged_ref is not None else None
        if busy in ("mid-turn", "awaiting permission"):
            skip(f"deferred ({busy})", wt)
            continue
        # keep the branch ref when new unpushed work sits on top of the merge head
        merged_head = merged_branches.get(wt.branch)
        delete_branch = merged_head is not None and not has_unique_commits(
            wt.path, merged_head
        )
        _teardown_worktree(
            wt, cwds, repo_path, repo_name, dry=dry, delete_branch=delete_branch
        )


def _branch_reap_reason(ctx: RepoCycle, branch: str, default: str | None) -> str | None:
    # merged-first, so a squash-merged branch with a deleted remote is still recognised;
    # None on any git failure (branch_commits_ahead yields -1): unverifiable means keep
    merged_head = ctx.merged_branches_deep.get(branch)
    if merged_head is not None:
        return (
            "merged PR"
            if branch_commits_ahead(ctx.repo_path, merged_head, branch) == 0
            else None
        )
    if (
        not has_remote_branch(ctx.repo_path, branch)
        and default is not None
        and branch_commits_ahead(ctx.repo_path, f"origin/{default}", branch) == 0
    ):
        return "no remote, contained in default"
    return None


def _reap_branch_refs(ctx: RepoCycle) -> None:
    default = origin_head_branch(ctx.repo_path)
    # worktrees read fresh, not from ctx.wts: a spawn earlier this cycle may have added one
    wt_branches = {wt.branch for wt in worktrees_basic(ctx.repo_path)}
    open_pr_branches = {pr.branch for pr in ctx.prs if pr.state == "OPEN"}
    for branch in list_local_branches(ctx.repo_path):
        if branch in MAIN_BRANCHES or branch == default:
            continue
        if branch in wt_branches or branch in open_pr_branches:
            continue
        reason = _branch_reap_reason(ctx, branch, default)
        if reason is None:
            continue
        action = "[dry] reap-branch" if ctx.dry else "reap-branch"
        print(f"  {verb(action)} {bold(branch)}  {dim(reason)}", flush=True)
        if ctx.dry:
            continue
        ok, err = delete_local_branch(ctx.repo_path, branch)
        if not ok:
            print(
                f"  warn: git branch -D {branch} failed: {err}",
                file=sys.stderr,
                flush=True,
            )


def _refresh_base_distance(
    repo_path: Path,
    wts: list[Worktree],
    default: str | None,
    *,
    base_remote: str = "origin",
    pr_bases: dict[str, str] | None = None,
) -> dict[str, int]:
    # Base = the open PR's base branch, else the repo default. -1 invalidates the cached readings.
    feature = [w for w in wts if not w.is_primary]
    distances: dict[str, int] = {}
    pr_bases = pr_bases or {}

    def _invalidate(targets: list[Worktree]) -> None:
        for wt in targets:
            write_base_distance(wt.path, -1)
            write_base_ahead(wt.path, -1)

    by_base: dict[str, list[Worktree]] = {}
    for wt in feature:
        base = pr_bases.get(wt.branch) or default
        if not base:
            _invalidate([wt])
            continue
        by_base.setdefault(base, []).append(wt)

    for base, group in by_base.items():
        try:
            res = fetch(repo_path, "--quiet", base_remote, base)
        except OSError as e:
            print(
                f"  {yellow('skip')} base-distance refresh for {repo_path.name}: {e}",
                file=sys.stderr,
                flush=True,
            )
            _invalidate(group)
            continue
        if res.returncode != 0:
            print(
                f"  {yellow('skip')} base-distance refresh for {repo_path.name}: "
                f"fetch {base_remote} {base} exited {res.returncode}: "
                f"{res.stderr.strip()}",
                file=sys.stderr,
                flush=True,
            )
            _invalidate(group)
            continue
        for wt in group:
            n = behind_of_base(wt.path, base, remote=base_remote)
            distances[wt.branch] = n
            write_base_distance(wt.path, n)
            write_base_ahead(wt.path, ahead_of_base(wt.path, base, remote=base_remote))
    return distances


@dataclass
class RepoCycle:
    cfg: dict
    repo_path: Path
    owner: str
    name: str
    self_user: str
    wts: list[Worktree]
    prs: list[PR]
    tracked: dict[str, tuple[PR, Worktree]]
    names: dict[str, str]
    cwds: dict[str, Path]
    merged_branches: dict[str, str]
    merged_branches_deep: dict[str, str]
    pill_state: dict  # persists across cycles
    dry: bool
    headless: bool
    # False when the workspace-state fetch failed: skip spawn/skills to avoid duplicating unlisted workspaces
    workspace_state_ok: bool = True
    host: str = ""  # "" for github.com; every `gh api` call must state it
    default_branch: str | None = None
    prefs: dict[int, NudgePref] = field(default_factory=dict)
    base_distance: dict[str, int] = field(default_factory=dict)
    pr_payloads: dict[str, dict] = field(default_factory=dict)
    review_candidates: list[OpenPRHead] = field(default_factory=list)
    repo_entry: dict = field(default_factory=dict)
    # branch -> this cycle's resolved ticket block; pr_payloads is a pre-write snapshot and would lag
    linear_blocks: dict[str, dict | None] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.owner}/{self.name}"


def _repo_name_color(repo_entry: dict) -> Colorizer:
    return CMUX_COLOR_ANSI.get(repo_entry.get("sidebar_color") or "", bold)


def _live_nudge(repo_path: Path | None, pr: PR) -> str | None:
    """The PR's issue as GitHub says now, or the cached one when there is no repo
    to ask. The cache can hold a CI failure a rerun already cleared (a rerun does
    not move `updatedAt`), while the snooze baseline was read live. None when gh
    cannot answer."""
    if repo_path is None:
        return pr.nudge_issue
    live = fetch_wake_snapshot(repo_path, pr.number)
    return None if live is None else str(live.get("nudge") or "")


def _resolve_prefs(
    repo_name: str, prs: list[PR], repo_path: Path | None = None
) -> dict[int, NudgePref]:
    """Load each PR's nudge pref, waking expired snoozes.

    A snooze wakes on an event: review activity (wake_signature differs); new work (a non-empty
    nudge_issue differing from the snapshot); or a push to a PR I'm reviewing (not mine, both
    heads known and different). Absent snapshots wake nothing.
    """
    prefs: dict[int, NudgePref] = {}
    woke: set[int] = set()
    for pr in prs:
        pref = _load_nudge_pref(pref_key(repo_name, pr.number))
        reason = ""
        if pref.snoozed:
            if pref.wake_on != wake_signature(pr.total_from_others, pr.review_decision):
                reason = "review activity"
            elif pr.nudge_issue and pr.nudge_issue != pref.wake_nudge:
                live = _live_nudge(repo_path, pr)
                if live and live != pref.wake_nudge:
                    reason = live
            elif (
                not pr.mine
                and pref.wake_head
                and pr.head_oid
                and pr.head_oid != pref.wake_head
            ):
                reason = "new commits"
        if reason:
            _wake(repo_name, pr.number, pref, reason)
            woke.add(pr.number)
        prefs[pr.number] = pref
    _wake_chains(repo_name, prs, prefs, woke)
    return prefs


def _wake(repo_name: str, number: int, pref: NudgePref, reason: str) -> None:
    pref.snoozed = False
    pref.wake_on = ""
    pref.wake_nudge = ""
    pref.wake_head = ""
    save_pref(pref_key(repo_name, number), pref)
    print(f"  {verb('woke')} #{number} {dim(f'({reason})')}", flush=True)


def _wake_chains(
    repo_name: str, prs: list[PR], prefs: dict[int, NudgePref], woke: set[int]
) -> None:
    # a stack is one unit of attention: waking any member wakes the rest
    if not woke:
        return
    for chain in find_stacks(prs):
        numbers = [pr.number for pr in chain]
        if woke.isdisjoint(numbers):
            continue
        for number in numbers:
            pref = prefs.get(number)
            if pref is not None and pref.snoozed:
                _wake(repo_name, number, pref, "stacked on a woken PR")


def _prepare_cycle(
    repo_entry: dict,
    self_user: str,
    *,
    cfg: dict,
    pr_cache: dict,
    pill_state: dict,
    dry: bool,
) -> RepoCycle | None:
    repo_path = Path(os.path.expanduser(repo_entry["path"]))
    if not repo_path.is_dir():
        print(
            f"  {yellow('skip')} {repo_entry.get('name', repo_path.name)}: "
            f"path does not exist ({repo_path})",
            flush=True,
        )
        return None
    # host first: the login is per host, so an enterprise PR would otherwise read as a coworker's
    try:
        owner, name, host = repo_identity(repo_path)
    except RuntimeError as e:
        print(f"  {yellow('skip')} {repo_path}: {e}", flush=True)
        return None
    if host:
        self_user = self_user_for_host(host) or self_user

    # before listing, so teardown never acts on a worktree dir deleted out-of-band
    prune_worktrees(repo_path)

    headless = _cache_only()
    workspace_state_ok = True
    with ThreadPoolExecutor(max_workers=4) as ex:
        wts_fut = ex.submit(
            worktrees,
            repo_path,
            repo_entry.get("branch_prefix", ""),
            repo_entry.get("name", ""),
            repo_entry.get("sidebar_tag", ""),
            repo_entry.get("sidebar_color") or "",
        )
        state_fut = ex.submit(workspace_state) if has_workspace_backend() else None
        merged_fut = ex.submit(
            fetch_merged_branches,
            owner,
            name,
            cutoff_days=int(cfg.get("autoclose_age_days", 14)),
            host=host,
        )
        merged_deep_fut = ex.submit(
            fetch_merged_branches,
            owner,
            name,
            cutoff_days=_DEEP_MERGED_CUTOFF_DAYS,
            host=host,
        )
        wts = wts_fut.result()
        try:
            names, cwds = ({}, {}) if state_fut is None else state_fut.result()
        except CmuxUnavailable as e:
            if not headless:
                print(
                    f"  {yellow('skip')} {owner}/{name}: cmux unavailable: {e}",
                    flush=True,
                )
                return None
            # limux: degrade to empty cwds rather than skipping the repo
            print(
                f"  {yellow('warn')} {owner}/{name}: workspace state unavailable: {e}",
                file=sys.stderr,
                flush=True,
            )
            names, cwds = {}, {}
            workspace_state_ok = False
        merged_branches = merged_fut.result()
        merged_branches_deep = merged_deep_fut.result()
    for sha in {merged_branches[w.branch] for w in wts if w.branch in merged_branches}:
        fetch_missing_commit(repo_path, sha)

    branches = sorted({w.branch for w in wts if w.branch not in MAIN_BRANCHES})
    try:
        prs = list_relevant_prs(
            owner,
            name,
            self_user,
            branches,
            cache=pr_cache,
            host=host,
            self_approval_only=self_approval_only(cfg),
        )
    except RuntimeError as e:
        print(
            f"  {yellow('skip')} {owner}/{name}: list_relevant_prs failed: {e}",
            flush=True,
        )
        return None

    review_candidates: list[OpenPRHead] = []
    if repo_entry.get("review_prs") and has_workspace_backend():
        try:
            review_candidates = list_open_pr_heads(
                owner, name, host=host, self_user=self_user
            )
        except RuntimeError as e:
            print(
                f"  {yellow('warn')} {owner}/{name}: review_prs open-PR fetch failed: {e}",
                file=sys.stderr,
                flush=True,
            )

    tracked = find_cockpit_workspaces(prs, wts, names=names, cwds=cwds)
    # the one mute-state read per cycle
    prefs = _resolve_prefs(f"{owner}/{name}", prs, repo_path)
    mine = sum(1 for pr in prs if pr.author == self_user)
    feature_wts = [w for w in wts if w.branch not in MAIN_BRANCHES]
    wip_count = sum(1 for w in feature_wts if w.dirty)
    ts = datetime.now().isoformat(timespec="seconds")
    print(
        f"{green(f'[{ts}]')} {_repo_name_color(repo_entry)(f'{owner}/{name}')}  "
        f"mine: {mine}  coworker-with-wt: {len(prs) - mine}  "
        f"worktrees: {len(feature_wts)}  tracked: {len(tracked)}  wip: {wip_count}",
        flush=True,
    )
    return RepoCycle(
        cfg=cfg,
        repo_entry=repo_entry,
        repo_path=repo_path,
        owner=owner,
        name=name,
        self_user=self_user,
        wts=wts,
        prs=prs,
        tracked=tracked,
        names=names,
        cwds=cwds,
        merged_branches=merged_branches,
        merged_branches_deep=merged_branches_deep,
        pill_state=pill_state,
        dry=dry,
        headless=headless,
        workspace_state_ok=workspace_state_ok,
        host=host,
        default_branch=origin_head_branch(repo_path),
        prefs=prefs,
        review_candidates=review_candidates,
    )


def _write_pr_caches(ctx: RepoCycle) -> None:
    ctx.pr_payloads = load_pr_payloads_by_branch(ctx.key)  # pre-write snapshot
    if ctx.dry:
        return
    ctx.base_distance = _refresh_base_distance(
        ctx.repo_path,
        ctx.wts,
        ctx.default_branch,
        base_remote=base_remote(ctx.cfg, ctx.repo_entry),
        pr_bases={p.branch: p.base for p in ctx.prs if p.state == "OPEN" and p.base},
    )
    for wt in ctx.wts:
        write_git_state_cache(wt.path, wt.repo_name, wt.sidebar_tag, wt.sidebar_color)
    wt_by_branch = {wt.branch: wt for wt in ctx.wts}
    open_branches = {p.branch for p in ctx.prs if p.state == "OPEN"}
    # must run before the write loop: write_pr_cache overwrites the snapshot the carry decision reads
    _prefetch_linear_blocks(ctx)
    for pr in ctx.prs:
        pref = ctx.prefs.get(pr.number)
        wt_opt = wt_by_branch.get(pr.branch)
        ticket = ctx.linear_blocks.get(pr.branch)  # None leaves the field untouched
        reused = _is_reused_branch_merge(wt_opt, pr)
        other_author = pr.author if pr.author != ctx.self_user else ""
        write_pr_cache(
            ctx.key,
            pr,
            wt_opt,
            pref,
            ticket=ticket,
            reused_branch=reused,
            other_author=other_author,
        )
        if wt_opt is None:
            continue
        if reused:
            # clear only when no live open PR shares the branch: that PR writes the cells itself
            if pr.branch not in open_branches:
                clear_pr_flat_cells(wt_opt.path)
            continue
        write_worktree_pr_cache(
            wt_opt.path,
            state=pr.state,
            is_draft=pr.is_draft,
            review_decision=pr.review_decision,
            number=pr.number,
            title=pr.title,
            ci_glyph=ci_glyph(pr.ci),
            muted=muted_payload(pref),
            snoozed=snoozed_payload(pref),
            comments=pr.unaddressed,
            total=pr.total_from_others,
            author=other_author,
            nudge=pr.nudge_issue,
            ticket_id=ticket_pill_id(ticket),
            base=pr.base,
        )
    drop_bare_name_pr_caches(ctx.owner, ctx.name)
    prune_superseded_pr_caches(ctx.key)
    # reload: downstream needs this tick's `reusedBranch` flags and the post-prune winners
    ctx.pr_payloads = load_pr_payloads_by_branch(ctx.key)


def _dedupe_workspaces(ctx: RepoCycle) -> set[str]:
    """Close duplicate workspaces (keep the lowest ref number per group); return surviving refs.

    ctx.names/cwds are machine-wide, so a workspace whose cwd is outside this repo is never
    grouped. Group key is the live feature-worktree path, else the name: workspace names truncate
    to 30 chars, and name-keying churned spawn→close→respawn for long same-prefix branches.
    """

    def _close_extras(refs_sorted: list[str]) -> None:
        keep_name = ctx.names.get(refs_sorted[0], refs_sorted[0])
        for extra in refs_sorted[1:]:
            extra_name = ctx.names.get(extra, extra)
            print(
                f"  {verb('duplicate')} {extra_name} → {extra}  (keeping {keep_name})",
                flush=True,
            )
            if not ctx.dry:
                cmux_close_workspace_best_effort(extra)

    feature_wt_paths = {wt.path.resolve() for wt in ctx.wts if not wt.is_primary}
    own_refs = set(owned_refs(ctx.cwds, ctx.repo_path, ctx.wts))

    def _group_key(ref: str, ws_name: str) -> object:
        cwd = ctx.cwds.get(ref)
        if cwd is not None and cwd.resolve() in feature_wt_paths:
            return cwd.resolve()
        return ws_name

    groups: dict[object, list[str]] = {}
    for ref, ws_name in ctx.names.items():
        if ref not in own_refs:
            continue
        groups.setdefault(_group_key(ref, ws_name), []).append(ref)
    keep_refs: set[str] = set()
    for refs in groups.values():
        refs_sorted = sorted(refs, key=lambda r: int(r.split(":")[1]))
        keep_refs.add(refs_sorted[0])
        _close_extras(refs_sorted)
    return keep_refs


def _refresh_tracked_pills(
    ctx: RepoCycle, keep_refs: set[str]
) -> tuple[bool, list, list]:
    tracked_kept = [
        (ref, pr, wt) for ref, (pr, wt) in ctx.tracked.items() if ref in keep_refs
    ]
    mine_items = sorted(
        (t for t in tracked_kept if t[1].author == ctx.self_user),
        key=lambda t: -t[1].number,
    )
    others_items = sorted(
        (t for t in tracked_kept if t[1].author != ctx.self_user),
        key=lambda t: -t[1].number,
    )

    printed_refresh = False
    for group_label, group in (("mine", mine_items), ("coworkers", others_items)):
        header_printed = False

        def say(text: str, group_label: str = group_label) -> None:
            nonlocal header_printed
            if not header_printed:
                print(f"  {dim(group_label)}", flush=True)
                header_printed = True
            print(text, flush=True)

        for ref, pr, wt in group:
            label = ctx.names.get(ref, ref)
            if rename_workspace_if_needed(ref, wt.workspace_name, label, dry=ctx.dry):
                say(f"    {verb('renamed')} {cyan(label)} → {cyan(wt.workspace_name)}")
                printed_refresh = True
                label = wt.workspace_name
            pref = ctx.prefs.get(pr.number)
            pr_payload = ctx.pr_payloads.get(pr.branch)
            if pr_payload and pr_payload.get("reusedBranch"):
                # branch reused after its PR merged/closed: blank the pills and never nudge
                blank: frozenset = frozenset()
                changed = ctx.pill_state.get(ref) != blank
                if changed:
                    if not ctx.dry:
                        clear_pr_pills(ref)
                    say(
                        f"    {verb('suppressed')} {blue(f'#{pr.number}')} → "
                        f"{cyan(label)}  {dim('(branch reused — merged PR hidden)')}"
                    )
                    printed_refresh = True
                    if not ctx.dry:
                        ctx.pill_state[ref] = blank
                continue
            desired = frozenset(status_pills(pr, wt, ctx.self_user, pref))
            changed = ctx.pill_state.get(ref) != desired
            if changed:
                if not ctx.dry:
                    apply_pills(ref, pr, wt, ctx.self_user, pref)
                op = " rebasing" if wt.rebasing else (" merging" if wt.merging else "")
                say(
                    f"    {verb('refreshed')} {blue(f'#{pr.number}')} → {cyan(label)}  "
                    f"[{issue_color(pr.display_issue)(pr.display_issue + op)}]"
                )
                printed_refresh = True
                if not ctx.dry:
                    ctx.pill_state[ref] = desired
            # nudge_issue already encodes the OPEN-only and mine-only gates;
            # auto_prompt: false leaves a session blank, so a nudge must not be its first prompt
            if pr.nudge_issue and (
                auto_prompt(ctx.cfg, ctx.repo_entry) or transcript.has_reply(wt.path)
            ):
                maybe_nudge(
                    ref,
                    _nudge_text(pr),
                    ctx.dry,
                    label,
                    pref_key=pref_key(ctx.key, pr.number),
                )
            _track_dev_done(ctx, ref, ctx.linear_blocks.get(pr.branch))
    return printed_refresh, mine_items, others_items


def _print_tracked_summary(
    ctx: RepoCycle, mine_items: list, others_items: list
) -> None:
    for group_label, group in (("mine", mine_items), ("coworkers", others_items)):
        labels = sorted(ctx.names.get(ref, ref) for ref, _, _ in group)
        if labels:
            print(
                f"  {verb('tracked')} {dim(group_label)}: {', '.join(cyan(lbl) for lbl in labels)}",
                flush=True,
            )


def _handle_orphans_and_close_stale(ctx: RepoCycle, keep_refs: set[str]) -> None:
    wt_by_name = {wt.workspace_name: wt for wt in ctx.wts}
    wt_by_path = {wt.path.resolve(): wt for wt in ctx.wts}
    pr_branches = {pr.branch for pr in ctx.prs}
    for ref in keep_refs:
        ws_name = ctx.names.get(ref, "")
        wt = _resolve_wt(ref, ws_name, ctx.cwds, wt_by_path, wt_by_name)
        if wt is None or wt.branch in pr_branches or wt.branch in MAIN_BRANCHES:
            continue
        _refresh_orphan(ctx, ref, wt, ws_name)


def _refresh_orphan(ctx: RepoCycle, ref: str, wt: Worktree, ws_name: str) -> None:
    """Display only, deliberately no push-or-close nudge: a branch without a PR is normal."""
    if _is_post_merge_stale(wt, ctx.merged_branches):
        print(
            f"  {verb('orphan')} {dim(f'{ws_name} ({wt.branch}) merged — autoclose may handle')}",
            flush=True,
        )
        return
    if rename_workspace_if_needed(ref, wt.workspace_name, ws_name, dry=ctx.dry):
        print(
            f"  {verb('renamed')} {cyan(ws_name)} → {cyan(wt.workspace_name)}",
            flush=True,
        )
        ws_name = wt.workspace_name
    behind_base = ctx.base_distance.get(wt.branch, 0)
    if not ctx.dry:
        cmux(
            "set-status",
            ORPHAN_KEY,
            ORPHAN_ICON,
            "--workspace",
            ref,
            "--color",
            ORANGE,
            check=False,
        )
        apply_wip_pill(ref, wt.dirty_count)
        apply_stale_pill(ref, behind_base)
        apply_lock_pill(ref, wt.locked)
    orphan_snap, tag = _orphan_snapshot(wt, behind_base)
    if ctx.pill_state.get(ref) != orphan_snap:
        print(
            f"  {verb('refreshed')} {cyan(ws_name)} → {ref}  [{yellow(tag)}]",
            flush=True,
        )
        if not ctx.dry:
            ctx.pill_state[ref] = orphan_snap


_SPAWN_LOG = COCKPIT_HOME / "spawn.log"
_SPAWN_INFLIGHT_TTL_SECONDS = (
    600  # two slow ticks: a kick must not double-launch an in-flight spawn
)
_SPAWN_BACKOFF_CAP_SECONDS = 6 * 3600


def _spawn_wait_seconds(launches: int) -> float:
    return min(
        _SPAWN_INFLIGHT_TTL_SECONDS * (1 << max(0, launches - 1)),
        _SPAWN_BACKOFF_CAP_SECONDS,
    )


def _bg_spawn_pr(
    ctx: RepoCycle, repo_name: str | None, number: int, branch: str, *, review: bool
) -> None:
    """Launch `cockpit new --pr N` detached so the slow tick never blocks on fetch + worktree add.

    Run via `-m cockpit.cli`, not by path: a path puts the package dir on sys.path[0], where
    cockpit.py shadows the package. The child's env drops every ticket-provider credential.
    """
    key = f"spawn:{ctx.owner}/{ctx.name}:{branch}"
    count_key = f"spawn-n:{ctx.owner}/{ctx.name}:{branch}"
    last = ctx.pill_state.get(key)
    n = ctx.pill_state.get(count_key)
    launches = n if isinstance(n, int) else 0
    now = time.monotonic()
    if isinstance(last, float) and (now - last) < _spawn_wait_seconds(launches):
        return
    label = "bg-review" if review else "bg-spawn"
    if ctx.dry:
        print(f"  [dry] {label} #{number} branch={branch}", flush=True)
        return
    cmd = [stable_python(), "-P", "-m", "cockpit.cli", "new", "--pr", str(number)]
    if repo_name:
        cmd += ["--repo", repo_name]
    if review:
        cmd += ["--review"]
        if command := review_command(ctx.cfg, ctx.repo_entry):
            cmd += ["--review-command", command]
    logfile: IO[bytes] | None = None
    try:
        logfile = _SPAWN_LOG.open("ab")
    except OSError:
        logfile = None
    sink: IO[bytes] | int = logfile if logfile is not None else subprocess.DEVNULL
    secrets = credential_env_names(ctx.cfg)
    child_env = {k: v for k, v in os.environ.items() if k not in secrets}
    try:
        subprocess.Popen(
            cmd,
            cwd=str(ctx.repo_path),
            stdout=sink,
            stderr=sink,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env=child_env,
        )
    except OSError as e:
        print(
            f"  {yellow('warn')} {label} #{number}: failed to launch spawn.py: {e}",
            file=sys.stderr,
            flush=True,
        )
        return
    finally:
        if logfile is not None:
            logfile.close()
    ctx.pill_state[key] = now
    ctx.pill_state[count_key] = launches + 1
    action_log.record(
        "spawn",
        actor="daemon",
        cwd=str(ctx.repo_path),
        detail={"pr": number, "repo": repo_name, "branch": branch, "review": review},
    )
    print(
        f"  {verb(label)} {bold(branch)}  #{number}"
        + (f"  {dim('(review)')}" if review else ""),
        flush=True,
    )


_SPAWN_ADOPT_GRACE_SECONDS = 120.0


def _too_young_to_adopt(wt: Worktree, why: str) -> bool:
    """`cockpit new` makes the worktree before its workspace; adopting inside that window double-spawns.

    worktree_age_seconds is inf for an unstattable path, which must keep failing open.
    """
    age = worktree_age_seconds(wt.path)
    if age >= _SPAWN_ADOPT_GRACE_SECONDS:
        return False
    print(
        f"  {verb('skip')} {dim(f'{why} {wt.short} — worktree is {age:.0f}s old, still settling')}",
        flush=True,
    )
    return True


def _held_elsewhere(
    wt: Worktree,
    why: str,
    sessions: dict[str, list[Path]] | None,
    cwds: dict[str, Path],
) -> bool:
    """True when a session started in another open workspace has `cd`'d into
    `wt`. The host workspace's cwd never follows that `cd`, so path matching
    alone reads `wt` as workspace-less and attaches a duplicate. `None`
    sessions (transcripts unreadable) fail open, as `_too_young_to_adopt` does.
    """
    if not sessions:
        return False
    host = transcript.held_by(wt.path, sessions, cwds.values())
    if host is None:
        return False
    print(
        f"  {verb('skip')} {dim(f'{why} {wt.short} — held by the session in {host}')}",
        flush=True,
    )
    return True


def _spawn_missing_workspaces(ctx: RepoCycle, repo_entry: dict) -> None:
    if not repo_entry.get("use_worktree", True):
        return
    # `watch` warned once at startup; a `--pr` child would only exit 2 and retry.
    if mod_missing_for_spawn():
        return
    repo_name = repo_entry.get("name")
    # Read only once a worktree is about to be attached — most ticks attach none.
    read_sessions = functools.cache(transcript.session_cwds)
    matched, skipped_self = match_worktrees(ctx.prs, ctx.wts, ctx.self_user)
    for pr in skipped_self:
        _bg_spawn_pr(ctx, repo_name, pr.number, pr.branch, review=False)
    tracked_pr_numbers = {pr.number for pr, _ in ctx.tracked.values()}
    for pr, wt in matched:
        if pr.number not in tracked_pr_numbers:
            if _too_young_to_adopt(wt, "pr-spawn"):
                continue
            if _held_elsewhere(wt, "pr-spawn", read_sessions(), ctx.cwds):
                continue
            spawn_pr_workspace(
                pr,
                wt,
                self_user=ctx.self_user,
                pref=ctx.prefs.get(pr.number),
                dry=ctx.dry,
                strip_env=credential_env_names(ctx.cfg),
                deny=deny_tools(ctx.cfg, repo_entry),
                sidebar_color=repo_entry.get("sidebar_color"),
                seed=auto_prompt(ctx.cfg, repo_entry),
            )
    if ctx.review_candidates:
        allow_dependabot = bool(repo_entry.get("dependabot"))
        # external authors' PR content is untrusted: skip unless collaborator or opted in
        allow_external = review_external(repo_entry)
        existing_branches = {w.branch for w in ctx.wts}
        for cand in ctx.review_candidates:
            if cand.author == ctx.self_user:
                continue
            if not allow_dependabot and is_dependabot(cand.author):
                continue
            if (
                not allow_external
                and cand.author_association not in COLLABORATOR_ASSOCIATIONS
            ):
                continue
            if cand.branch in existing_branches:
                continue
            _bg_spawn_pr(ctx, repo_name, cand.number, cand.branch, review=True)
    pr_branches = {pr.branch for pr in ctx.prs}
    my_prefix = f"{ctx.self_user}/"
    covered_paths = {p.resolve() for p in ctx.cwds.values()}
    # name -> live cwds: a same-named workspace at another existing path is a cross-repo clash
    name_to_paths: dict[str, set[Path]] = {}
    for ref, ws_name in ctx.names.items():
        cwd = ctx.cwds.get(ref)
        if cwd is None:
            continue
        resolved = cwd.resolve()
        if resolved.exists():
            name_to_paths.setdefault(ws_name, set()).add(resolved)
    for wt in ctx.wts:
        if not wt.branch.startswith(my_prefix) or wt.branch in pr_branches:
            continue
        if wt.path.resolve() in covered_paths:
            continue
        if _is_post_merge_stale(wt, ctx.merged_branches):
            print(
                f"  {verb('skip')} {dim(f'orphan-spawn {wt.short} — branch {wt.branch} has merged PR')}",
                flush=True,
            )
            continue
        clash = name_to_paths.get(wt.workspace_name, set()) - {wt.path.resolve()}
        if clash:
            other = sorted(str(p) for p in clash)[0]
            print(
                f"  {verb('skip')} {dim(f'orphan-spawn {wt.workspace_name} — workspace name already used by {other}')}",
                flush=True,
            )
            continue
        if _too_young_to_adopt(wt, "orphan-spawn"):
            continue
        if _held_elsewhere(wt, "orphan-spawn", read_sessions(), ctx.cwds):
            continue
        spawn_orphan_workspace(
            wt,
            dry=ctx.dry,
            strip_env=credential_env_names(ctx.cfg),
            deny=deny_tools(ctx.cfg, repo_entry),
            # the prefix is author-chosen: a fork head named `<login>/x` is not mine
            review=head_is_foreign(wt.branch, ctx.repo_path, ctx.self_user),
            sidebar_color=repo_entry.get("sidebar_color"),
            seed=auto_prompt(ctx.cfg, repo_entry),
        )


def _resolve_skill_prompt(name: str, repo_path: Path) -> str | None:
    # global ~/.claude skills win over the managed repo's own
    rel = Path(".claude") / "skills" / name / "skill.md"
    if (Path.home() / rel).exists() or (repo_path / rel).exists():
        return f"/{name}"
    return None


def _run_repo_skills(
    repo_entry: dict, *, dry: bool, strip_env: Iterable[str], deny: Iterable[str]
) -> None:
    repo_path = Path(repo_entry["path"]).expanduser().resolve()

    for skill in repo_entry.get("fast_skills") or []:
        prompt = _resolve_skill_prompt(skill, repo_path)
        if prompt is None:
            print(
                f"  {yellow('skip')} fast_skill {skill!r}: skill.md not found",
                flush=True,
            )
            continue
        # A headless child inherits the daemon's workspace id; without this its
        # mod would write the daemon workspace's pills.
        command = claude_command(
            prompt,
            print_mode=True,
            strip_env=[*strip_env, "CMUX_WORKSPACE_ID", DELIVER_ID_ENV],
            deny=deny,
        )
        if dry:
            print(f"  dry: {command} in {repo_path}", flush=True)
            continue
        # claude_command shell-quotes the prompt; it is a single string, hence shell=True
        subprocess.run(command, shell=True, cwd=repo_path)  # noqa: S602

    slow_skills = repo_entry.get("slow_skills") or []
    if slow_skills and not dry and mod_missing_for_spawn():
        return
    if slow_skills:
        try:
            existing = set(workspace_names().values())
        except CmuxUnavailable:
            return
    for skill in slow_skills:
        prompt = _resolve_skill_prompt(skill, repo_path)
        if prompt is None:
            print(
                f"  {yellow('skip')} slow_skill {skill!r}: skill.md not found",
                flush=True,
            )
            continue
        ws_name = f"skill-{skill}"
        if ws_name in existing:
            continue
        launch = split_for_launch(prompt)
        command = claude_command(
            launch.initial, strip_env=strip_env, deny=deny, set_env=launch.env
        )
        if dry:
            extra = "".join(f" + followup {t!r}" for t in launch.queued)
            print(
                f"  dry: spawn workspace {ws_name!r} with {command!r}{extra}",
                flush=True,
            )
            continue
        ref = spawn_workspace(ws_name, repo_path, command)
        if ref is not None:
            deliver_id = launch_deliver_id(ref, launch)
            set_session_color(
                ref, repo_entry.get("sidebar_color"), deliver_id=deliver_id
            )
            for text in launch.queued:
                if not deliver_followup(ref, text, tag="skill", deliver_id=deliver_id):
                    print(
                        f"  {yellow('warn')} slow_skill {skill!r}: not delivered",
                        flush=True,
                    )


def _pile_workspace_pending(ctx: RepoCycle, owned: set[str]) -> bool:
    # spawning runs after the fold pass, so a restart would otherwise dissolve a fold about to refill
    live = {pr.branch for ref, (pr, _wt) in ctx.tracked.items() if ref in owned}
    branches = {wt.branch for wt in ctx.wts}
    return any(
        pr.state == "OPEN"
        and pr.branch in branches
        and pr.branch not in live
        and (not pr.mine or (ctx.prefs.get(pr.number) or NudgePref()).snoozed)
        for pr in ctx.prs
    )


def _repo_owned_refs(ctx: RepoCycle, keep_refs: set[str]) -> list[str]:
    return owned_refs(
        {r: c for r, c in ctx.cwds.items() if r in keep_refs}, ctx.repo_path, ctx.wts
    )


def _apply_repo_colors(ctx: RepoCycle, repo_entry: dict, keep_refs: set[str]) -> None:
    color = repo_entry.get("sidebar_color")
    if not color or ctx.dry:
        return
    apply_color(_repo_owned_refs(ctx, keep_refs), color, ctx.pill_state)


def _stack_group_name(tip: Worktree, size: int) -> str:
    return f"{tag_workspace_name(tip.label, tip.sidebar_tag)} ({size})"


def _review_bucket_key(repo_entry: dict) -> str:
    # a team's PRs are one review queue across its repos; org-less repos bucket alone
    return str(repo_entry.get("org") or repo_entry.get("name") or "")


def _fold_tag(cfg: dict, repo_entry: dict) -> str:
    # Read from the org block (not the member's merged tag, which would name the whole fold after
    # one repo); `{repo}` expands to nothing because a fold spans repos.
    org = repo_entry.get("org")
    block = (cfg.get("orgs") or {}).get(org) if org else repo_entry
    tag = (block or {}).get("sidebar_tag")
    if not isinstance(tag, str):
        return ""
    return tag.replace(REPO_TAG_TOKEN, "").strip()


def _review_group_name(key: str, size: int, tag: str = "") -> str:
    return f"{tag or key} reviews ({size})"


def _snoozed_group_name(key: str, size: int, tag: str = "") -> str:
    return f"{tag} 💤 ({size}) {key}" if tag else f"💤 ({size}) {key}"


@dataclass
class ReviewFolds:
    """Cross-repo accumulator for the trailing sidebar folds; filled per repo, drained once by cycle_all."""

    buckets: dict[str, list[str]] = field(
        default_factory=dict
    )  # unread coworker PRs, by org/repo
    snoozed: dict[str, list[str]] = field(
        default_factory=dict
    )  # handed-back PRs (mine or not), by repo
    tags: dict[str, str] = field(
        default_factory=dict
    )  # bucket -> sidebar_tag naming its folds
    snoozed_tags: dict[str, str] = field(default_factory=dict)
    snoozed_buckets: dict[str, str] = field(default_factory=dict)
    owned: set[str] = field(
        default_factory=set
    )  # live refs of every repo: spares hand-added workspaces
    # cmux's ref -> cwd, so the cross-repo dissolve tells cockpit's anchors from a user's workspace
    cwds: dict[str, Path] = field(default_factory=dict)
    # a repo dropped out before contributing: an absent bucket then means "not asked", not "empty"
    partial: bool = False


def _reconcile_sidebar_groups(
    ctx: RepoCycle, keep_refs: set[str], folds: ReviewFolds | None = None
) -> None:
    """Fold this repo's workspaces into one cmux group per stacked-PR chain and collect its
    coworker/snoozed PRs into `folds`.

    Precedence on overlap (a workspace lives in one group): stacks, then snoozed, then reviews.
    A chain whose tip is snoozed gets no group: it joins the repo's snoozed pile whole, but only
    when `folds` exists (a repo-scoped kick has none). Only groups overlapping this repo's
    workspaces are touched, plus stack-iconed groups holding only their own anchor.
    """
    if ctx.dry:
        return
    owned = set(_repo_owned_refs(ctx, keep_refs))
    if folds is not None:
        folds.cwds.update(ctx.cwds)
        if _pile_workspace_pending(ctx, owned):
            folds.partial = True
    if not owned:
        return
    tracked = {
        pr.branch: (ref, wt)
        for ref, (pr, wt) in ctx.tracked.items()
        if ref in owned and pr.branch
    }

    desired: list[tuple[str, list[str]]] = []
    stacked: set[str] = set()
    snoozed_chains: list[str] = []
    for chain in find_stacks(ctx.prs):
        present = [pr for pr in chain if pr.branch in tracked]
        if len(present) < 2:
            continue
        # find_stacks is root-first: the last member is the tip, which names the group and leads it
        ordered = [tracked[pr.branch] for pr in (present[-1], *present[:-1])]
        refs = [ref for ref, _ in ordered]
        stacked.update(refs)
        tip = ctx.prefs.get(present[-1].number) or NudgePref()
        if folds is not None and tip.snoozed:
            snoozed_chains.extend(refs)
            continue
        desired.append((_stack_group_name(ordered[0][1], len(refs)), refs))

    if folds is not None:
        folds.owned |= owned

        def _pile(pick: Callable[[PR], bool], taken: set[str]) -> list[str]:
            return [
                ref
                for ref, (pr, _wt) in sorted(
                    ctx.tracked.items(), key=lambda kv: kv[1][0].number
                )
                if ref in owned and ref not in taken and pick(pr)
            ]

        # snoozed before reviews; `stacked` keeps a snoozed stack member with its chain
        snoozed = snoozed_chains + _pile(
            lambda pr: bool((ctx.prefs.get(pr.number) or NudgePref()).snoozed), stacked
        )
        bucket = _review_bucket_key(ctx.repo_entry)
        tag = _fold_tag(ctx.cfg, ctx.repo_entry)
        folds.tags[bucket] = tag
        repo_key = str(ctx.repo_entry.get("name") or ctx.name)
        folds.snoozed_tags[repo_key] = tag
        folds.snoozed_buckets[repo_key] = bucket
        folds.snoozed.setdefault(repo_key, []).extend(snoozed)
        folds.buckets.setdefault(bucket, []).extend(
            _pile(lambda pr: not pr.mine, stacked | set(snoozed))
        )

    live = list_workspace_groups()
    all_groups = [
        g for g in live if g.icon not in (REVIEW_GROUP_ICON, SNOOZE_GROUP_ICON)
    ]
    mine = [g for g in all_groups if owned & set(g.members)]
    # a group headed by one of this repo's workspaces swallows that row: dissolve and rebuild it
    groups = [g for g in mine if g.anchor not in owned]
    # a stack group left holding only its own anchor would strand as a duplicate header
    strays = [
        g
        for g in all_groups
        if g not in mine and g.icon == STACK_GROUP_ICON and set(g.members) <= {g.anchor}
    ]

    # Removals and dissolves run before any add or create, so an add never meets a ref still
    # grouped elsewhere, and `remove --workspace` cannot pull one out of a group just joined.
    plan: list[tuple[str, list[str], WorkspaceGroup | None]] = []
    matched: set[str] = set()
    for name, refs in desired:
        group = _match_stack_group(groups, refs, matched)
        if group is not None:
            matched.add(group.ref)
        plan.append((name, refs, group))

    holder = {ref: g.ref for g in live for ref in g.members}
    removals: dict[str, None] = {}
    for _name, refs, group in plan:
        # stacks win overlap: a member still in another group, a trailing fold included, leaves it
        for ref in refs:
            if holder.get(ref) not in (None, group.ref if group else None):
                removals[ref] = None
        if group is None:
            continue
        for ref in group.members:
            if (
                ref in owned and ref not in refs
            ):  # a hand-added foreign member is the user's
                removals[ref] = None
    for ref in removals:
        remove_from_workspace_group(ref)
    for group in mine + strays:
        if group.ref not in matched:
            ungroup_workspaces(group.ref)
            # close only cockpit's own header: a hand-made group's anchor is the user's workspace
            if group.anchor not in owned and is_cockpit_anchor(group.anchor, ctx.cwds):
                cmux_close_workspace_best_effort(group.anchor)
            print(f"  {verb('ungrouped')} {cyan(group.name)}", flush=True)

    for name, refs, group in plan:
        if group is None:
            created = create_workspace_group(name, refs, icon=STACK_GROUP_ICON)
            if created is not None:
                print(
                    f"  {verb('grouped')} {cyan(name)} {dim(' → '.join(refs))}",
                    flush=True,
                )
            continue
        if group.name != name:
            rename_workspace_group(group.ref, name)
        rename_group_anchor(group.anchor, name)
        for ref in refs:
            if ref not in group.members:
                add_to_workspace_group(group.ref, ref)


# (bucket attr, tag attr, icon, header namer); reviews sit above snoozed within an org
_TRAILING_FOLDS: tuple[tuple[str, str, str, Callable[[str, int, str], str]], ...] = (
    ("buckets", "tags", REVIEW_GROUP_ICON, _review_group_name),
    ("snoozed", "snoozed_tags", SNOOZE_GROUP_ICON, _snoozed_group_name),
)
_TRAILING_ICONS = frozenset(icon for *_, icon, _ in _TRAILING_FOLDS)
_FOLD_RECORD_PREFIX = "fold:"


def _fold_record_key(icon: str, bucket: str) -> str:
    return f"{_FOLD_RECORD_PREFIX}{icon}:{bucket}"


def restore_trailing_folds(pill_state: dict, *, dry: bool = False) -> None:
    """Fast-tick replay of the folds the slow pass recorded in `pill_state` (in memory on purpose).

    It only ever creates: never dissolves, renames or re-members. Guards: a failed group read
    (None) gives up rather than duplicating every fold; refs are filtered to live workspaces; a
    live group of the same icon sharing a member means the fold is present.
    """
    if dry:
        return
    records = {k: v for k, v in pill_state.items() if k.startswith(_FOLD_RECORD_PREFIX)}
    if not records:
        return
    live = read_workspace_groups()
    if live is None:
        return
    try:
        names, _cwds = workspace_state()
    except CmuxUnavailable:
        return
    for key, record in sorted(records.items()):
        icon = key.split(":", 2)[1]
        refs = [ref for ref in record.get("refs") or () if ref in names]
        if not refs:
            continue
        if any(g.icon == icon and set(refs) & set(g.members) for g in live):
            continue
        name = record.get("name") or ""
        created = create_workspace_group(name, refs, icon=icon, collapsed=True)
        if created is None:
            continue
        move_workspace_group_to_end(created.ref)
        print(f"  {verb('regrouped')} {cyan(name)} {dim(' → '.join(refs))}", flush=True)
    lift_loose_workspaces(_TRAILING_ICONS)


def _reconcile_review_groups(
    folds: ReviewFolds, *, dry: bool, pill_state: dict | None = None
) -> None:
    """Cross-repo pass run once at the end of cycle_all: fold each org's coworker PRs and each
    repo's snoozed PRs into trailing groups (single members fold too), born collapsed, re-parked
    at the bottom. Every review/snooze-iconed group is cockpit's, so unmatched ones dissolve.

    `folds.partial` suspends dissolving and retiring fold records: an absent bucket from a repo
    that never reported is indistinguishable from an empty one, and dissolving closes a live
    anchor workspace. Each standing fold is recorded in `pill_state` for restore_trailing_folds.
    """
    if dry:
        return
    live = list_workspace_groups()
    # one read for both families, so every removal and dissolve runs before any add or create
    plan: list[
        tuple[tuple[str, int, str], str, list[str], str, WorkspaceGroup | None]
    ] = []
    dissolve: list[WorkspaceGroup] = []
    for family, (attr, tags_attr, icon, namer) in enumerate(_TRAILING_FOLDS):
        groups = [g for g in live if g.icon == icon]
        matched: set[str] = set()
        recorded: set[str] = set()
        for key, refs in sorted(getattr(folds, attr).items()):
            if not refs:
                continue
            name = namer(key, len(refs), getattr(folds, tags_attr).get(key, ""))
            if pill_state is not None:
                record_key = _fold_record_key(icon, key)
                recorded.add(record_key)
                pill_state[record_key] = {"name": name, "refs": list(refs)}
            # an anchor that is one of the pile's own workspaces swallows that row: rebuild instead
            group = _match_stack_group(
                [g for g in groups if g.anchor not in folds.owned], refs, matched
            )
            if group is not None:
                matched.add(group.ref)
            plan.append(
                (_fold_order(folds, attr, family, key), name, refs, icon, group)
            )
        if folds.partial:
            continue
        if pill_state is not None:
            for stale in [
                k
                for k in pill_state
                if k.startswith(f"{_FOLD_RECORD_PREFIX}{icon}:") and k not in recorded
            ]:
                del pill_state[stale]
        dissolve.extend(g for g in groups if g.ref not in matched)

    # pull a ref out of whichever group holds it before the add, which cmux might refuse
    holder = {ref: g.ref for g in live for ref in g.members if ref != g.anchor}
    removals: dict[str, None] = {}
    for *_, refs, _icon, group in plan:
        for ref in refs:
            if ref in holder and (group is None or holder[ref] != group.ref):
                removals[ref] = None
        if group is None:
            continue
        for ref in group.members:
            if ref in folds.owned and ref not in refs:
                removals[ref] = None
    for ref in removals:
        remove_from_workspace_group(ref)
    for group in dissolve:
        ungroup_workspaces(group.ref)
        if group.anchor not in folds.owned and is_cockpit_anchor(
            group.anchor, folds.cwds
        ):
            cmux_close_workspace_best_effort(group.anchor)
        print(f"  {verb('ungrouped')} {cyan(group.name)}", flush=True)

    standing: list[tuple[tuple[str, int, str], str]] = []
    for order, name, refs, icon, group in plan:
        if group is None:
            created = create_workspace_group(name, refs, icon=icon, collapsed=True)
            if created is not None:
                standing.append((order, created.ref))
                print(
                    f"  {verb('grouped')} {cyan(name)} {dim(' → '.join(refs))}",
                    flush=True,
                )
            continue
        if group.name != name:
            rename_workspace_group(group.ref, name)
        rename_group_anchor(group.anchor, name)
        for ref in refs:
            if ref not in group.members:
                add_to_workspace_group(group.ref, ref)
        standing.append((order, group.ref))
    # each move-to-end lands below the previous one, so sorted order lays the folds out
    for _order, ref in sorted(standing):
        move_workspace_group_to_end(ref)
    if standing:
        lift_loose_workspaces(_TRAILING_ICONS)


def _fold_order(
    folds: ReviewFolds, attr: str, family: int, key: str
) -> tuple[str, int, str]:
    bucket = folds.snoozed_buckets.get(key, key) if attr == "snoozed" else key
    return (bucket, family, key)


def _match_stack_group(
    groups: list[WorkspaceGroup], refs: list[str], matched: set[str]
) -> WorkspaceGroup | None:
    # by membership, never name (names collide across repos); the root's group wins
    for candidate in (
        (g for g in groups if refs[0] in g.members),
        (g for g in groups if set(refs) & set(g.members)),
    ):
        group = next((g for g in candidate if g.ref not in matched), None)
        if group is not None:
            return group
    return None


def _reconcile_worktree_lifecycle(ctx: RepoCycle, *, dry: bool) -> None:
    _maybe_autoclose(
        ctx.repo_path,
        ctx.key,
        ctx.wts,
        ctx.merged_branches,
        ctx.cwds,
        prs=ctx.prs,
        dry=dry,
    )
    _reap_branch_refs(ctx)


def _delivered_ticket_ids(ctx: RepoCycle) -> list[str]:
    return [
        str(ticket.get("id") or "")
        for block in ctx.linear_blocks.values()
        for ticket in (block or {}).get("tickets") or []
    ]


def _collect_ticket_inbox(ctx: RepoCycle, repo_entry: dict, inbox: TicketInbox) -> None:
    provider = provider_for(ctx.cfg, repo_entry)
    if provider is None:
        return
    inbox.add(
        bucket=_review_bucket_key(repo_entry),
        provider_name=provider.name,
        cred=tuple(provider.credential_envs(ctx.cfg, repo_entry)),
        scopes=tuple(provider.inbox_scopes(ctx.cfg, repo_entry)),
        nwo=f"{ctx.owner}/{ctx.name}",
        repo_entry=repo_entry,
    )
    inbox.active |= active_ticket_ids(
        (wt.branch for wt in ctx.wts), _delivered_ticket_ids(ctx)
    )


def cycle_repo(
    repo_entry: dict,
    self_user: str,
    *,
    dry: bool,
    pr_cache: dict,
    pill_state: dict,
    cfg: dict,
    folds: ReviewFolds | None = None,
    inbox: TicketInbox | None = None,
    spawn_failures: SpawnFailures | None = None,
    full_cycle: bool = False,
) -> None:
    ctx = _prepare_cycle(
        repo_entry,
        self_user,
        cfg=cfg,
        pr_cache=pr_cache,
        pill_state=pill_state,
        dry=dry,
    )
    if ctx is None:
        # skipped before contributing: its absent buckets must not read as "empty"
        _mark_partial(folds, inbox, spawn_failures)
        return
    _write_pr_caches(ctx)
    # a failed fetch returned None above, so an absent PR here means closed
    if full_cycle and not ctx.dry:
        prune_closed_pr_caches(
            ctx.key, {p.number for p in ctx.prs}, {wt.branch for wt in ctx.wts}
        )
    if spawn_failures is not None:
        spawn_failures.add(
            [f"{ctx.owner}/{ctx.name}", str(repo_entry.get("name") or "")],
            {p.number: (p.title, p.branch) for p in ctx.prs if p.state == "OPEN"},
            {wt.branch for wt in ctx.wts},
        )
    if inbox is not None:  # after _write_pr_caches, which resolves the ticket blocks
        _collect_ticket_inbox(ctx, repo_entry, inbox)

    # Tiers: cmux-only (pills/colors/dedup), workspace-capable (spawn/skills), backend-agnostic.
    workspaces_ready = has_workspace_backend() and ctx.workspace_state_ok
    if not ctx.headless:
        keep_refs = _dedupe_workspaces(ctx)
        printed_refresh, mine_items, others_items = _refresh_tracked_pills(
            ctx, keep_refs
        )
        if ctx.tracked and not printed_refresh:
            _print_tracked_summary(ctx, mine_items, others_items)
        _handle_orphans_and_close_stale(ctx, keep_refs)
        _apply_repo_colors(ctx, repo_entry, keep_refs)
        _reconcile_sidebar_groups(ctx, keep_refs, folds)
    if workspaces_ready:
        _spawn_missing_workspaces(ctx, repo_entry)
    _update_stale_branches(ctx)
    _transition_merged_tickets(ctx)
    _reconcile_worktree_lifecycle(ctx, dry=dry)
    log_ff_advances(
        ff_default_branch_worktrees(
            ctx.repo_path, ctx.wts, default=ctx.default_branch, dry=dry
        ),
        dry=dry,
    )
    if workspaces_ready:
        _run_repo_skills(
            repo_entry,
            dry=dry,
            strip_env=credential_env_names(ctx.cfg),
            deny=deny_tools(ctx.cfg, repo_entry),
        )


def _mark_partial(*accumulators) -> None:
    for acc in accumulators:
        if acc is not None:
            acc.partial = True


def _drain_close_requests(dry: bool) -> None:
    for path in daemon_signal.prune_stale():
        print(f"  close request expired unsent: {path.name}", flush=True)
    for path, req in daemon_signal.iter_pending():
        ok, blockers = teardown(req, dry=dry)
        if not dry:
            daemon_signal.record_result(req, ok=ok, blockers=blockers)
        if ok:
            if not dry:
                daemon_signal.pop(path)
            continue
        print(
            f"  {verb('refused', color=yellow)} {req.name or req.ref}: "
            + "; ".join(blockers),
            file=sys.stderr,
            flush=True,
        )
        if not dry:
            daemon_signal.pop(path)


def _reap_workspace_orphans(repos: list[dict], self_user: str, *, dry: bool) -> None:
    """Enqueue teardown of owned workspaces whose worktree is gone, only when Claude is idle.

    Ownership is derived from cwd (under a registered repo or one of its worktrees). The
    mine-prefix check only gates whether the stale local branch ref is also deleted.
    """
    all_wts: list[Worktree] = []
    repo_lookup: dict[Path, tuple[str, Path]] = {}
    registered_roots: dict[Path, tuple[str, Path]] = {}
    for entry in repos:
        repo_path = Path(os.path.expanduser(entry["path"]))
        if not repo_path.is_dir():
            continue
        repo_name = entry.get("name") or repo_path.name
        registered_roots[repo_path.resolve()] = (repo_name, repo_path)
        try:
            # sidebar_tag matters: matching is by workspace_name, and an untagged listing would
            # read a tagged live workspace as an orphan
            for wt in worktrees_basic(
                repo_path,
                entry.get("branch_prefix", ""),
                entry.get("name", ""),
                entry.get("sidebar_tag", ""),
            ):
                all_wts.append(wt)
                repo_lookup[wt.path.resolve()] = (repo_name, repo_path)
        except RuntimeError:
            continue

    wt_by_path = {wt.path.resolve(): wt for wt in all_wts}
    wt_by_name = {wt.workspace_name: wt for wt in all_wts}
    names, cwds = workspace_state()

    def _my_prefix(repo_path: Path) -> str:
        host = origin_host(repo_path)
        login = (self_user_for_host(host) if host else "") or self_user
        return f"{login}/"

    def _owning_repo(cwd: Path | None) -> tuple[str, Path] | None:
        if cwd is None:
            return None
        for parent in [cwd, *cwd.parents]:
            resolved = parent.resolve()
            hit = repo_lookup.get(resolved) or registered_roots.get(resolved)
            if hit:
                return hit
        return None

    for ref, ws_name in names.items():
        cwd = cwds.get(ref)
        if _resolve_wt(ref, ws_name, cwds, wt_by_path, wt_by_name) is not None:
            continue
        owner = _owning_repo(cwd)
        if owner is None:
            continue
        repo_name, repo_path = owner
        label = ws_name or ref
        if not workspace_is_idle(ref):
            print(
                f"  {verb('defer')} {dim(f'reap workspace {label} ({ref}) — not idle (Claude mid-turn)')}",
                flush=True,
            )
            continue
        req = TeardownRequest(
            ref=ref,
            name=ws_name,
            worktree_path=None,
            branch=ws_name if ws_name.startswith(_my_prefix(repo_path)) else None,
            repo_path=repo_path,
            repo_name=repo_name,
            forced=True,
        )
        action = "[dry] reap" if dry else "reap"
        print(
            f"  {verb(action)} {dim(f'orphan workspace {label} ({ref}) — no matching worktree (cwd={cwd})')}",
            flush=True,
        )
        if not dry:
            daemon_signal.enqueue(req)


class _StepClock:
    def __init__(self, on_progress: Callable[[str], None] | None) -> None:
        self._on_progress = on_progress
        self._label = ""
        self._started = 0.0

    def __call__(self, label: str) -> None:
        self.done()
        self._label, self._started = label, time.monotonic()
        if self._on_progress is not None:
            self._on_progress(label)

    def done(self) -> None:
        if self._label:
            elapsed = time.monotonic() - self._started
            print(f"  {dim(f'{self._label} took {elapsed:.1f}s')}", flush=True)
        self._label = ""


def _stamp() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _log_skip(what: str, err: object) -> None:
    print(f"[{_stamp()}] {yellow('skip')} {what}: {err}", file=sys.stderr, flush=True)


def cycle_all(
    cfg: dict,
    self_user: str,
    *,
    dry: bool,
    pr_cache: dict,
    pill_state: dict,
    on_repo_done: Callable[[], None] | None = None,
    only_repo: str | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> None:
    """Reconcile every managed repo serially.

    `on_repo_done` runs after each repo (read-side only: it must never write a cache cell).
    `only_repo` scopes to one repo path and skips the cross-repo sweeps; it still drains the
    close queue. `on_progress` receives each step's name as it starts.
    """
    ensure_state_dirs()
    repos = cfg.get("repos", [])
    if not repos:
        print(
            f"  {yellow('no managed repos')} — register one via `cockpit new` in a git repo",
            flush=True,
        )
        return
    if only_repo is not None:
        want = Path(os.path.expanduser(only_repo)).resolve()
        repos = [
            e for e in repos if Path(os.path.expanduser(e["path"])).resolve() == want
        ]
        if not repos:
            return
    else:
        # a parked repo is dormant; an explicit only_repo is a deliberate gesture and ignores it
        hidden = load_hidden()
        repos = [
            e
            for e in repos
            if str(Path(os.path.expanduser(e["path"])).resolve()) not in hidden
        ]
    _drain_close_requests(dry=dry)
    if only_repo is None and has_workspace_backend():
        try:
            close_gone_cwd_workspaces(dry=dry)
        except CmuxUnavailable as e:
            _log_skip("close_gone_cwd_workspaces: cmux unavailable", e)
    # all three accumulate across repos and drain once after every repo has reported
    full = only_repo is None
    folds = ReviewFolds() if full else None
    inbox = TicketInbox() if full else None
    spawn_failures = SpawnFailures() if full else None
    step = _StepClock(on_progress)
    for i, repo_entry in enumerate(repos, 1):
        name = repo_entry.get("name") or Path(repo_entry["path"]).name
        step(f"{i}/{len(repos)} {name}")
        try:
            cycle_repo(
                repo_entry,
                self_user,
                dry=dry,
                pr_cache=pr_cache,
                pill_state=pill_state,
                cfg=cfg,
                folds=folds,
                inbox=inbox,
                spawn_failures=spawn_failures,
                full_cycle=full,
            )
        except Exception as e:
            # any exception: a PR's text is author-controlled and must not stop other repos
            _mark_partial(folds, inbox, spawn_failures)
            print(
                f"[{_stamp()}] cycle error for {repo_entry.get('name')}: {e}\n{traceback.format_exc()}",
                file=sys.stderr,
                flush=True,
            )
        if on_repo_done is not None:
            try:
                on_repo_done()
            except Exception as e:  # a render hiccup can't stop the tick
                _log_skip(f"on_repo_done for {repo_entry.get('name')}", e)
    if inbox is not None:
        step("ticket inbox")
        try:
            publish_ticket_inbox(inbox, cfg, dry=dry)
        except (RuntimeError, subprocess.SubprocessError, OSError) as e:
            _log_skip("ticket inbox", e)
    if spawn_failures is not None:
        try:
            publish_spawn_failures(spawn_failures, dry=dry)
        except OSError as e:
            _log_skip("spawn failures", e)
    if spawn_failures is not None and not spawn_failures.partial and not dry:
        live = brief.open_keys(spawn_failures.open_prs)
        try:
            live_payloads = {k: p for k, p in load_pr_payloads().items() if k in live}
            now = datetime.now()
            brief.record(
                live_payloads,
                now.date().isoformat(),
                at=now.isoformat(timespec="seconds"),
                tickets=brief.ticket_states(load_ticket_inboxes(), live_payloads),
            )
        except OSError as e:
            _log_skip("brief", e)
    if folds is not None and not _cache_only():
        step("sidebar folds")
        try:
            _reconcile_review_groups(folds, dry=dry, pill_state=pill_state)
        except CmuxUnavailable as e:
            _log_skip("_reconcile_review_groups: cmux unavailable", e)
    # cmux-only: the idle gate reads the idle= pill that only cmux's Stop hook writes
    if full and not _cache_only():
        step("orphan reap")
        try:
            _reap_workspace_orphans(repos, self_user, dry=dry)
        except CmuxUnavailable as e:
            _log_skip("_reap_workspace_orphans: cmux unavailable", e)
    step.done()
