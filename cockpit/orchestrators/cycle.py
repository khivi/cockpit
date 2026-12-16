from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import IO

import cockpit.lib.daemon_signal as daemon_signal
from cockpit.lib import action_log, brief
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
    ORANGE,
    ORPHAN_ICON,
    ORPHAN_KEY,
    REVIEW_GROUP_ICON,
    SNOOZE_GROUP_ICON,
    STACK_GROUP_ICON,
    CmuxUnavailable,
    WorkspaceGroup,
    add_to_workspace_group,
    apply_devdone_pill,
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
    lift_loose_workspaces,
    list_workspace_groups,
    move_workspace_group_to_end,
    nudge_if_idle,
    read_workspace_groups,
    remove_from_workspace_group,
    rename_group_anchor,
    rename_workspace_group,
    rename_workspace_if_needed,
    rest_skip_reason,
    set_workspace_color,
    spawn_orphan_workspace,
    spawn_pr_workspace,
    spawn_workspace,
    status_pills,
    ungroup_workspaces,
    workspace_is_idle,
    workspace_names,
    workspace_state,
)
from cockpit.lib.colors import CMUX_COLOR_ANSI, Colorizer, blue, bold, cyan, dim, green, yellow
from cockpit.lib.config import (
    COCKPIT_HOME,
    REPO_TAG_TOKEN,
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
    ff_default_branch_worktrees,
    has_remote_branch,
    has_unique_commits,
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
from cockpit.lib.github_issues import close_issue, fetch_issue
from cockpit.lib.github_issues import viewer_login as github_viewer_login
from cockpit.lib.hidden import load_hidden
from cockpit.lib.issue_color import issue_color
from cockpit.lib.jira import fetch_issue_meta as jira_fetch_issue_meta
from cockpit.lib.jira import fetch_myself as jira_fetch_myself
from cockpit.lib.jira import transition_issue as jira_transition_issue
from cockpit.lib.linear import fetch_team_states, fetch_ticket_meta, fetch_viewer_id, update_ticket_state
from cockpit.lib.log_format import verb
from cockpit.lib.nudges import NudgePref, pref_key, save_pref, wake_signature
from cockpit.lib.nudges import load_pref as _load_nudge_pref
from cockpit.lib.pills import ci_glyph
from cockpit.lib.prompts import claude_command, split_prompt_prefix
from cockpit.lib.stacks import find_stacks
from cockpit.lib.tickets import TicketProvider, provider_for
from cockpit.lib.tool import has_workspace_backend, is_cmux
from cockpit.lib.trello import fetch_card_meta as trello_fetch_card_meta
from cockpit.lib.trello import fetch_myself as trello_fetch_myself
from cockpit.lib.trello import move_card as trello_move_card
from cockpit.orchestrators.spawn_failures import SpawnFailures
from cockpit.orchestrators.spawn_failures import publish as publish_spawn_failures
from cockpit.orchestrators.teardown import TeardownRequest, teardown
from cockpit.orchestrators.ticket_inbox import TicketInbox
from cockpit.orchestrators.ticket_inbox import active_ids as active_ticket_ids
from cockpit.orchestrators.ticket_inbox import publish as publish_ticket_inbox

_DEEP_MERGED_CUTOFF_DAYS = 36500  # effectively unbounded; gh clamps it to its search epoch
_DEVDONE_TITLE_MAX = 15
# Keys must cover gh.ACTIONABLE_ISSUES.
_NUDGE_DESC = {
    "comments": lambda pr: f"{pr.unaddressed} unresolved review thread(s) — reply or push fixes",
    "ci": lambda pr: f"CI is failing ({pr.ci}) — run `gh pr checks {pr.number}` and address it",
    "conflicts": lambda _pr: "merge conflicts vs base — rebase and force-push",
}


def _out(msg: str) -> None:
    print(msg, flush=True)


def _err(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _ts() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _nudge_text(pr: PR) -> str:
    desc = _NUDGE_DESC.get(pr.display_issue)
    detail = desc(pr) if desc else f"needs attention ({pr.display_issue})"
    return f"PR #{pr.number}: {detail}."


def _cache_only(cfg: dict) -> bool:
    return not is_cmux()


def maybe_nudge(ref: str, message: str, dry: bool, tag: str, *, pref_key: str | None = None) -> bool:
    if nudge_if_idle(ref, message, dry=dry, tag=tag, pref_key=pref_key):
        snippet = message if len(message) <= 60 else message[:57] + "..."
        _out(f"  {verb('nudged', color=yellow)} {tag} → {ref}  {dim(snippet)}")
        return True
    return False


def _ttl_seconds(cfg: dict, key: str, cycles: int) -> float:
    explicit = cfg.get(key)
    return float(explicit) if explicit is not None else cycles * float(cfg.get("slow_poll_interval_seconds", 300))


def _linear_state_ttl_seconds(cfg: dict) -> float:
    return _ttl_seconds(cfg, "linear_state_ttl_seconds", 3)


def _linear_identity_ttl_seconds(cfg: dict) -> float:
    return _ttl_seconds(cfg, "linear_identity_ttl_seconds", 12)


def _provider(ctx: RepoCycle) -> TicketProvider | None:
    return provider_for(ctx.cfg, ctx.repo_entry)


def _nwo(ctx: RepoCycle) -> str:
    return f"{ctx.owner}/{ctx.name}"


def _ticket_footer_ids(ctx: RepoCycle, pr: PR) -> list[str]:
    provider = _provider(ctx)
    return [] if provider is None else provider.parse_footers(pr.body, _nwo(ctx))


def _decide_linear_refetch(ctx: RepoCycle, pr: PR, now: float) -> tuple[str, object]:
    """("skip", None) no provider; ("carry", block) reuse prior snapshot; ("build", ids) refetch."""
    if _provider(ctx) is None:
        return "skip", None
    ids = _ticket_footer_ids(ctx, pr)
    prior_block = (ctx.pr_payloads.get(pr.branch) or {}).get("ticket")
    if prior_block:
        prior_ids = [t.get("id") for t in prior_block.get("tickets", [])]
        fresh = now - float(prior_block.get("fetched_at", 0)) < _linear_state_ttl_seconds(ctx.cfg)
        # a block without `provider` predates the rename and must be rebuilt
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
            builds.append((pr.branch, data))  # type: ignore[arg-type]
            due.update(data)  # type: ignore[arg-type]
        else:
            ctx.linear_blocks[pr.branch] = None
    if builds:
        states = _fetch_ticket_states(ctx, sorted(due)) if due else {}
        titles = _fetch_ticket_titles(ctx, sorted(due)) if due else {}
        provider = _provider(ctx)
        for branch, ids in builds:
            ctx.linear_blocks[branch] = {
                "tickets": [{"id": t, "state": states.get(t), "title": titles.get(t)} for t in ids],
                "fetched_at": now,
                "provider": provider.name if provider else "",
            }
    for pr in ctx.prs:
        _stamp_ticket_urls(ctx, pr)


def _stamp_ticket_urls(ctx: RepoCycle, pr: PR) -> None:
    # Runs on carried blocks too and writes None, so a stale link can't outlive its footer.
    provider = _provider(ctx)
    block = ctx.linear_blocks.get(pr.branch)
    if provider is None or not block:
        return
    for ticket in block.get("tickets") or []:
        ticket["url"] = provider.ticket_url(
            str(ticket.get("id") or ""),
            repo_nwo=_nwo(ctx),
            repo_dir=str(ctx.repo_path),
            pr_number=pr.number,
            body=pr.body or "",
        )


def _fetch_ticket_states(ctx: RepoCycle, ids: list[str]) -> dict[str, str | None]:
    provider = _provider(ctx)
    if provider is None:
        return {}
    return provider.fetch_states(
        ids, repo_nwo=_nwo(ctx), repo_dir=str(ctx.repo_path), cfg=ctx.cfg, repo_entry=ctx.repo_entry
    )


def _fetch_ticket_titles(ctx: RepoCycle, ids: list[str]) -> dict[str, str | None]:
    provider = _provider(ctx)
    if provider is None:
        return {}
    return provider.fetch_titles(
        ids, repo_nwo=_nwo(ctx), repo_dir=str(ctx.repo_path), cfg=ctx.cfg, repo_entry=ctx.repo_entry
    )


def _track_dev_done(ctx: RepoCycle, ref: str, block: dict | None) -> None:
    """Pill is raised only when every delivered ticket is in the dev-done state."""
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
        if pr_opt is not None and pr_opt.author != self_user:
            matched.append((pr_opt, wt))
    return matched, skipped_self


def _resolve_wt(ref: str, ws_name: str, cwds: dict[str, Path], wt_by_path: dict, wt_by_name: dict) -> Worktree | None:
    cwd = cwds.get(ref)
    if cwd is not None and (wt := wt_by_path.get(cwd.resolve())) is not None:
        return wt
    return wt_by_name.get(ws_name)


def _orphan_snapshot(wt: Worktree, behind_base: int) -> tuple[frozenset[tuple[str, str]], str]:
    stale_tag = f" stale ↻{behind_base}" if behind_base > 0 else ""
    tag = f"orphan{' wip' if wt.dirty else ''}{stale_tag}"
    snap = frozenset(
        [
            ("orphan", ORPHAN_ICON),
            ("wip", str(wt.dirty_count) if wt.dirty else ""),
            ("stale", str(behind_base) if behind_base > 0 else ""),
        ]
    )
    return snap, tag


def _is_post_merge_stale(wt: Worktree, merged_branches: dict[str, str]) -> bool:
    """Merged PR head is still an ancestor of HEAD (False once the branch name is reused on a new lineage)."""
    merged_head = merged_branches.get(wt.branch)
    return merged_head is not None and is_ancestor(wt.path, merged_head)


def _is_reused_branch_merge(wt: Worktree | None, pr: PR) -> bool:
    if wt is None or not pr.head_oid:
        return False
    if str(pr.state).upper() not in ("MERGED", "CLOSED"):
        return False
    return not is_ancestor(wt.path, pr.head_oid)


def _is_orphan_main_sibling(wt: Worktree) -> bool:
    # unlanded == -1 means git failed: unknown, don't sweep
    return wt.dirty_count <= 0 and wt.unlanded == 0


def _teardown_worktree(
    wt: Worktree, cwds: dict[str, Path], repo_path: Path, repo_name: str, *, dry: bool, delete_branch: bool = False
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


def _workspace_ref_for_path(wt_path: Path, cwds: dict[str, Path]) -> str | None:
    target = wt_path.resolve()
    return next((ref for ref, cwd in cwds.items() if cwd.resolve() == target), None)


def _cached_linear_identity(ctx: RepoCycle, key: str, fetch: Callable[[], object]) -> object:
    """pill_state-cached identity lookup; only truthy results are cached so failures retry."""
    now = time.time()
    entry = ctx.pill_state.get(key)
    if isinstance(entry, dict) and (now - float(entry.get("ts", 0))) < _linear_identity_ttl_seconds(ctx.cfg):
        return entry.get("value")
    value = fetch()
    if value:
        ctx.pill_state[key] = {"value": value, "ts": now}
    return value


def _secret_fingerprint(*parts: str) -> str:
    # Keys identity caches by the resolved credential (never stored), so per-org keys stay isolated.
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:12]


def _cached_viewer_id(ctx: RepoCycle, api_key: str) -> str | None:
    return _cached_linear_identity(  # type: ignore[return-value]
        ctx, f"linear-viewer:{_secret_fingerprint(api_key)}", lambda: fetch_viewer_id(api_key=api_key)
    )


def _cached_team_states(ctx: RepoCycle, team_id: str, api_key: str) -> dict | None:
    return _cached_linear_identity(  # type: ignore[return-value]
        ctx, f"linear-team-states:{team_id}", lambda: fetch_team_states(team_id, api_key=api_key)
    )


def _cached_github_viewer(ctx: RepoCycle) -> str | None:
    return _cached_linear_identity(  # type: ignore[return-value]
        ctx, "github-viewer", lambda: github_viewer_login(repo_dir=str(ctx.repo_path))
    )


def _cached_jira_viewer(ctx: RepoCycle, site: str, email: str, token: str) -> str | None:
    return _cached_linear_identity(  # type: ignore[return-value]
        ctx,
        f"jira-viewer:{_secret_fingerprint(token, site, email)}",
        lambda: jira_fetch_myself(site_url=site, email=email, token=token),
    )


def _cached_trello_viewer(ctx: RepoCycle, key: str, token: str) -> str | None:
    return _cached_linear_identity(  # type: ignore[return-value]
        ctx, f"trello-viewer:{_secret_fingerprint(key, token)}", lambda: trello_fetch_myself(key=key, token=token)
    )


def _update_branch_candidates(ctx: RepoCycle) -> list[tuple[PR, Worktree | None]]:
    """Approved or snoozed PRs only: the quiescent states where nobody is mid-turn on the branch."""
    by_branch = {branch: wt for branch, (_pr, wt) in ctx.tracked.items()}
    out = []
    for pr in ctx.prs:
        pref = ctx.prefs.get(pr.number)
        if pr.review_decision == "APPROVED" or (pref and pref.snoozed):
            out.append((pr, by_branch.get(pr.branch)))
    return out


def _update_stale_branches(ctx: RepoCycle) -> None:
    if ctx.dry or not update_stale_branches(ctx.cfg, ctx.repo_entry):
        return
    method = update_branch_method(ctx.cfg, ctx.repo_entry)
    repo_dir = str(ctx.repo_path)
    dismissal: dict[str, bool] = {}
    for pr, wt in _update_branch_candidates(ctx):
        # keyed by head oid: a new push is a new question, a failed attempt doesn't retry forever
        marker = f"update-branch:{_nwo(ctx)}:{pr.number}:{pr.head_oid}"
        if ctx.pill_state.get(marker):
            continue
        dismisses: bool | None = None
        if pr.review_decision == "APPROVED" and pr.base:
            if pr.base not in dismissal:
                ruleset = branch_dismisses_stale_reviews(_nwo(ctx), pr.base, repo_dir=repo_dir, host=ctx.host)
                # fails closed: wrongly guessing "safe" would silently discard an approval
                dismissal[pr.base] = True if ruleset is None else ruleset
            dismisses = pr.dismisses_stale_reviews or dismissal[pr.base]
        reason = pr.update_branch_skip_reason(dismisses=dismisses)
        if reason:
            if pr.stale_vs_base:
                _out(f"  {verb('update-branch', color=yellow)} #{pr.number} skipped {dim(f'({reason})')}")
                ctx.pill_state[marker] = True
            continue
        prior_head = pr.head_oid or ""
        ctx.pill_state[marker] = True
        ok, detail = update_pull_request_branch(pr.node_id, prior_head, method=method, repo_dir=repo_dir, host=ctx.host)
        if not ok:
            ctx.pill_state.pop(marker, None)
            _out(f"  {verb('update-branch', color=yellow)} #{pr.number}: {detail or 'failed'} — will retry")
            continue
        _out(f"  {verb('update-branch')} #{pr.number} {method.lower()}d onto {pr.base or 'base'}")
        _sync_updated_worktree(wt, pr, prior_head, method)


def _sync_updated_worktree(wt: Worktree | None, pr: PR, prior_head: str, method: str) -> None:
    # Only REBASE rewrites the head; MERGE fast-forwards on its own.
    if method != "REBASE" or wt is None:
        return
    if resync_to_origin(wt.path, pr.branch, expected_head=prior_head):
        _out(f"    {dim(f'resynced {wt.short} to origin/{pr.branch}')}")
    else:
        _out(f"    {verb('update-branch', color=yellow)} {wt.short} {dim('diverged — local changes, resync by hand')}")


def _transition_merged_tickets(ctx: RepoCycle) -> None:
    if ctx.dry:
        return
    provider = _provider(ctx)
    if provider is None:
        return
    handler = {
        "linear": _transition_merged_linear,
        "github": _transition_merged_github,
        "jira": _transition_merged_jira,
        "trello": _transition_merged_trello,
    }.get(provider.name)
    if handler:
        handler(ctx)


def _each_merged_ticket(ctx: RepoCycle, viewer_fn, fetch_meta, step) -> None:
    """Walk delivered tickets of post-merge worktrees; `step` returns False on a failed write (retry next tick).

    The viewer is resolved lazily and an unknown viewer moves nothing; the marker is set
    once the ticket was actually evaluated so a kept merged worktree isn't re-queried.
    """
    viewer = None
    resolved = False
    for wt in ctx.wts:
        if wt.is_primary or wt.branch in MAIN_BRANCHES or not _is_post_merge_stale(wt, ctx.merged_branches):
            continue
        payload = find_pr_payload(wt.branch, ctx.key)
        for entry in ((payload or {}).get("ticket") or {}).get("tickets") or []:
            tid = entry.get("id")
            if not tid:
                continue
            marker = f"merged-done:{_nwo(ctx)}:{tid}"
            if ctx.pill_state.get(marker):
                continue
            if not resolved:
                viewer, resolved = viewer_fn(), True
            if not viewer:
                continue
            meta = fetch_meta(tid)
            if not meta:
                continue
            ctx.pill_state[marker] = True
            if step(tid, meta, viewer, wt) is False:
                ctx.pill_state.pop(marker, None)


def _transition_merged_linear(ctx: RepoCycle) -> None:
    if ctx.dry or not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    if not linear_team_keys(ctx.cfg, ctx.repo_entry):
        return
    api_key = linear_api_key(ctx.cfg, ctx.repo_entry)
    if not api_key:
        return
    target = linear_merge_done(ctx.cfg, ctx.repo_entry)
    target_cf = target.casefold()

    def step(tid, meta, viewer, wt):
        if meta.get("assignee_id") != viewer:
            return None
        if (meta.get("state") or "").casefold() == target_cf or meta.get("type") == "canceled":
            return None
        team_id = meta.get("team_id")
        if not team_id:
            return None
        state_id = (_cached_team_states(ctx, team_id, api_key) or {}).get(target_cf)
        if not state_id:
            _out(f"  {verb('linear', color=yellow)} {dim(tid)}: target state {target!r} not found for its team — skipped")
            return None
        if update_ticket_state(meta["id"], state_id, api_key=api_key):
            _out(f"  {verb('linear')} {tid} → {target} {dim(f'(merged {wt.short})')}")
            return True
        _out(f"  {verb('linear', color=yellow)} {dim(tid)}: transition to {target!r} failed — will retry")
        return False

    _each_merged_ticket(
        ctx, lambda: _cached_viewer_id(ctx, api_key), lambda tid: fetch_ticket_meta(tid, api_key=api_key), step
    )


def _transition_merged_github(ctx: RepoCycle) -> None:
    if not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    nwo = _nwo(ctx)
    repo_dir = str(ctx.repo_path)

    def step(ref, issue, viewer, wt):
        if viewer not in (issue.get("assignees") or []) or issue.get("state") == "closed":
            return None
        if close_issue(ref, repo_nwo=nwo, repo_dir=repo_dir):
            _out(f"  {verb('github')} {ref} closed {dim(f'(merged {wt.short})')}")
            return True
        _out(f"  {verb('github', color=yellow)} {dim(ref)}: close failed — will retry")
        return False

    _each_merged_ticket(
        ctx,
        lambda: _cached_github_viewer(ctx),
        lambda ref: fetch_issue(ref, repo_nwo=nwo, repo_dir=repo_dir),
        step,
    )


def _transition_merged_jira(ctx: RepoCycle) -> None:
    if not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    site = jira_site_url(ctx.cfg, ctx.repo_entry)
    email = jira_email(ctx.cfg, ctx.repo_entry)
    token = jira_api_token(ctx.cfg, ctx.repo_entry)
    if not site or not email or not token:
        return
    target = jira_merge_done(ctx.cfg, ctx.repo_entry)

    def step(key, meta, viewer, wt):
        if meta.get("assignee_id") != viewer or (meta.get("status") or "").casefold() == target.casefold():
            return None
        if jira_transition_issue(key, target, site_url=site, email=email, token=token):
            _out(f"  {verb('jira')} {key} → {target} {dim(f'(merged {wt.short})')}")
            return True
        _out(f"  {verb('jira', color=yellow)} {dim(key)}: transition to {target!r} failed — will retry")
        return False

    _each_merged_ticket(
        ctx,
        lambda: _cached_jira_viewer(ctx, site, email, token),
        lambda key: jira_fetch_issue_meta(key, site_url=site, email=email, token=token),
        step,
    )


def _transition_merged_trello(ctx: RepoCycle) -> None:
    if not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    target = trello_merge_done(ctx.cfg, ctx.repo_entry)
    if not target:
        return
    api_key = trello_api_key(ctx.cfg, ctx.repo_entry)
    api_token = trello_api_token(ctx.cfg, ctx.repo_entry)
    if not api_key or not api_token:
        return

    def step(ref, meta, viewer, wt):
        if viewer not in (meta.get("members") or []) or (meta.get("list") or "").casefold() == target.casefold():
            return None
        if trello_move_card(ref, target, key=api_key, token=api_token):
            _out(f"  {verb('trello')} {ref} → {target} {dim(f'(merged {wt.short})')}")
            return True
        _out(f"  {verb('trello', color=yellow)} {dim(ref)}: move to {target!r} failed — will retry")
        return False

    _each_merged_ticket(
        ctx,
        lambda: _cached_trello_viewer(ctx, api_key, api_token),
        lambda ref: trello_fetch_card_meta(ref, key=api_key, token=api_token),
        step,
    )


def _maybe_autoclose(
    repo_path: Path,
    repo_name: str,
    wts: list[Worktree],
    merged_branches: dict[str, str],
    cwds: dict[str, Path],
    *,
    prs: list[PR] | None = None,
    prefs: dict[int, NudgePref] | None = None,
    dry: bool,
) -> None:
    """A merged PR is the only trigger for teardown; open-PR, draft, red-CI, unaddressed and muted PRs hold it back."""
    pr_by_branch = {pr.branch: pr for pr in (prs or [])}
    skipped = lambda msg: _out(f"  {verb('autoclose')} {dim(msg)}")  # noqa: E731
    for wt in wts:
        if wt.is_primary:
            continue
        if wt.branch in MAIN_BRANCHES:
            if _is_orphan_main_sibling(wt):
                _teardown_worktree(wt, cwds, repo_path, repo_name, dry=dry)
            elif wt.dirty_count > 0 and not dry:
                ref = _workspace_ref_for_path(wt.path, cwds)
                if ref is not None:
                    apply_wip_pill(ref, wt.dirty_count)
            continue
        if not _is_post_merge_stale(wt, merged_branches):
            continue
        # the PR left the open set, so nothing else would clear a pill left on a kept workspace
        merged_ref = _workspace_ref_for_path(wt.path, cwds)
        if merged_ref is not None and not dry:
            apply_devdone_pill(merged_ref, None)
        if wt.dirty_count > 0:
            _out(f"  {verb('autoclose')} {dim(f'skipped (uncommitted) {wt.short}')} {dim(f'({wt.dirty_count} dirty)')}")
            continue
        pr = pr_by_branch.get(wt.branch)
        if pr is not None and pr.state == "OPEN":
            # branch reused for a live PR: tearing down would loop with the spawn pass
            skipped(f"skipped (PR #{pr.number} open) {wt.short}")
            continue
        if pr is not None and (prefs or {}).get(pr.number, NudgePref()).muted:
            skipped(f"skipped (muted #{pr.number}) {wt.short}")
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
                skipped(f"skipped ({', '.join(reasons)}) {wt.short}")
                continue
        # only a definite busy verdict defers; shell-only / non-cmux workspaces must still close
        busy = rest_skip_reason(merged_ref) if merged_ref is not None else None
        if busy in ("mid-turn", "awaiting permission"):
            skipped(f"deferred ({busy}) {wt.short}")
            continue
        # keep the branch ref when commits sit on top of the merge head: it is their only handle
        merged_head = merged_branches.get(wt.branch)
        delete_branch = merged_head is not None and not has_unique_commits(wt.path, merged_head)
        _teardown_worktree(wt, cwds, repo_path, repo_name, dry=dry, delete_branch=delete_branch)


def _branch_reap_reason(ctx: RepoCycle, branch: str, default: str | None) -> str | None:
    """Merged-first, so a squash-merged branch with a deleted remote is still recognised; None on any git failure."""
    merged_head = ctx.merged_branches_deep.get(branch)
    if merged_head is not None:
        return "merged PR" if branch_commits_ahead(ctx.repo_path, merged_head, branch) == 0 else None
    if (
        not has_remote_branch(ctx.repo_path, branch)
        and default is not None
        and branch_commits_ahead(ctx.repo_path, f"origin/{default}", branch) == 0
    ):
        return "no remote, contained in default"
    return None


def _reap_branch_refs(ctx: RepoCycle) -> None:
    default = origin_head_branch(ctx.repo_path)
    # worktrees read fresh, not from ctx.wts: a worktree spawned this cycle must not look branch-less
    wt_branches = {wt.branch for wt in worktrees_basic(ctx.repo_path)}
    open_pr_branches = {pr.branch for pr in ctx.prs if pr.state == "OPEN"}
    for branch in list_local_branches(ctx.repo_path):
        if branch in MAIN_BRANCHES or branch == default or branch in wt_branches or branch in open_pr_branches:
            continue
        reason = _branch_reap_reason(ctx, branch, default)
        if reason is None:
            continue
        _out(f"  {verb('[dry] reap-branch' if ctx.dry else 'reap-branch')} {bold(branch)}  {dim(reason)}")
        if ctx.dry:
            continue
        ok, err = delete_local_branch(ctx.repo_path, branch)
        if not ok:
            _err(f"  warn: git branch -D {branch} failed: {err}")


def _refresh_base_distance(
    repo_path: Path,
    wts: list[Worktree],
    default: str | None,
    *,
    base_remote: str = "origin",
    pr_bases: dict[str, str] | None = None,
) -> dict[str, int]:
    """Fetch each distinct base once, cache behind/ahead per feature worktree; -1 invalidates."""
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
        if base:
            by_base.setdefault(base, []).append(wt)
        else:
            _invalidate([wt])
    for base, group in by_base.items():
        try:
            res = fetch(repo_path, "--quiet", base_remote, base)
        except OSError as e:
            _err(f"  {yellow('skip')} base-distance refresh for {repo_path.name}: {e}")
            _invalidate(group)
            continue
        if res.returncode != 0:
            _err(
                f"  {yellow('skip')} base-distance refresh for {repo_path.name}: "
                f"fetch {base_remote} {base} exited {res.returncode}: {res.stderr.strip()}"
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
    pill_state: dict
    dry: bool
    headless: bool
    workspace_state_ok: bool = True  # False after a limux listing failure: skip spawn tier, cwds unreliable
    host: str = ""  # "" for github.com; `gh api` ignores the cwd so the host must be explicit
    default_branch: str | None = None
    prefs: dict[int, NudgePref] = field(default_factory=dict)
    base_distance: dict[str, int] = field(default_factory=dict)
    pr_payloads: dict[str, dict] = field(default_factory=dict)
    review_candidates: list[OpenPRHead] = field(default_factory=list)
    repo_entry: dict = field(default_factory=dict)
    # branch -> ticket block resolved this cycle; fresher than the pre-write pr_payloads snapshot
    linear_blocks: dict[str, dict | None] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.owner}/{self.name}"


def _repo_name_color(repo_entry: dict) -> Colorizer:
    return CMUX_COLOR_ANSI.get(repo_entry.get("sidebar_color") or "", bold)


def _resolve_prefs(repo_name: str, prs: list[PR]) -> dict[int, NudgePref]:
    """Load each PR's pref and wake expired snoozes: review activity, a new non-empty nudge issue,
    or (reviews only) a push. Done here so every consumer sees the woken pref in the same tick."""
    prefs: dict[int, NudgePref] = {}
    woke: set[int] = set()
    for pr in prs:
        pref = _load_nudge_pref(pref_key(repo_name, pr.number))
        reason = ""
        if pref.snoozed:
            if pref.wake_on != wake_signature(pr.total_from_others, pr.review_decision):
                reason = "review activity"
            elif pr.nudge_issue and pr.nudge_issue != pref.wake_nudge:
                reason = pr.nudge_issue
            elif not pr.mine and pref.wake_head and pr.head_oid and pr.head_oid != pref.wake_head:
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
    _out(f"  {verb('woke')} #{number} {dim(f'({reason})')}")


def _wake_chains(repo_name: str, prs: list[PR], prefs: dict[int, NudgePref], woke: set[int]) -> None:
    """A stacked chain is one unit of attention: waking any member wakes the rest."""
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
    repo_entry: dict, self_user: str, *, cfg: dict, pr_cache: dict, pill_state: dict, dry: bool
) -> RepoCycle | None:
    """None means skip this repo for the cycle."""
    repo_path = Path(os.path.expanduser(repo_entry["path"]))
    if not repo_path.is_dir():
        _out(f"  {yellow('skip')} {repo_entry.get('name', repo_path.name)}: path does not exist ({repo_path})")
        return None
    try:
        owner, name, host = repo_identity(repo_path)
    except RuntimeError as e:
        _out(f"  {yellow('skip')} {repo_path}: {e}")
        return None
    if host:
        self_user = self_user_for_host(host) or self_user
    prune_worktrees(repo_path)

    headless = _cache_only(cfg)
    workspace_state_ok = True
    with ThreadPoolExecutor(max_workers=4) as ex:
        wts_fut = ex.submit(
            worktrees,
            repo_path,
            repo_entry.get("branch_prefix", ""),
            repo_entry.get("name", ""),
            repo_entry.get("sidebar_tag", ""),
        )
        state_fut = ex.submit(workspace_state) if has_workspace_backend() else None
        merged_fut = ex.submit(
            fetch_merged_branches, owner, name, cutoff_days=int(cfg.get("autoclose_age_days", 14)), host=host
        )
        merged_deep_fut = ex.submit(
            fetch_merged_branches, owner, name, cutoff_days=_DEEP_MERGED_CUTOFF_DAYS, host=host
        )
        wts = wts_fut.result()
        try:
            names, cwds = ({}, {}) if state_fut is None else state_fut.result()
        except CmuxUnavailable as e:
            if not headless:
                _out(f"  {yellow('skip')} {owner}/{name}: cmux unavailable: {e}")
                return None
            # limux: degrade to empty cwds rather than skip the repo
            _err(f"  {yellow('warn')} {owner}/{name}: workspace state unavailable: {e}")
            names, cwds = {}, {}
            workspace_state_ok = False
        merged_branches = merged_fut.result()
        merged_branches_deep = merged_deep_fut.result()

    branches = sorted({w.branch for w in wts if w.branch not in MAIN_BRANCHES})
    try:
        prs = list_relevant_prs(owner, name, self_user, branches, cache=pr_cache, host=host)
    except RuntimeError as e:
        _out(f"  {yellow('skip')} {owner}/{name}: list_relevant_prs failed: {e}")
        return None

    review_candidates: list[OpenPRHead] = []
    if repo_entry.get("review_prs") and has_workspace_backend():
        try:
            review_candidates = list_open_pr_heads(owner, name, host=host, self_user=self_user)
        except RuntimeError as e:
            _err(f"  {yellow('warn')} {owner}/{name}: review_prs open-PR fetch failed: {e}")

    tracked = find_cockpit_workspaces(prs, wts, names=names, cwds=cwds)
    prefs = _resolve_prefs(f"{owner}/{name}", prs)
    mine = sum(1 for pr in prs if pr.author == self_user)
    feature_wts = [w for w in wts if w.branch not in MAIN_BRANCHES]
    _out(
        f"{green(f'[{_ts()}]')} {_repo_name_color(repo_entry)(f'{owner}/{name}')}  "
        f"mine: {mine}  coworker-with-wt: {len(prs) - mine}  "
        f"worktrees: {len(feature_wts)}  tracked: {len(tracked)}  wip: {sum(1 for w in feature_wts if w.dirty)}"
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
    ctx.pr_payloads = load_pr_payloads_by_branch(ctx.key)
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
        write_git_state_cache(wt.path, wt.repo_name, wt.sidebar_tag)
    wt_by_branch = {wt.branch: wt for wt in ctx.wts}
    open_branches = {p.branch for p in ctx.prs if p.state == "OPEN"}
    # must precede the write loop: write_pr_cache overwrites the snapshot the carry/rebuild decision reads
    _prefetch_linear_blocks(ctx)
    for pr in ctx.prs:
        pref = ctx.prefs.get(pr.number)
        wt_opt = wt_by_branch.get(pr.branch)
        ticket = ctx.linear_blocks.get(pr.branch)
        reused = _is_reused_branch_merge(wt_opt, pr)
        other_author = pr.author if pr.author != ctx.self_user else ""
        write_pr_cache(ctx.key, pr, wt_opt, pref, ticket=ticket, reused_branch=reused, other_author=other_author)
        if wt_opt is None:
            continue  # flat cells are keyed by worktree
        if reused:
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
    ctx.pr_payloads = load_pr_payloads_by_branch(ctx.key)


def _under(cwd: Path, roots: set[Path]) -> bool:
    resolved = cwd.resolve()
    return any(parent in roots for parent in (resolved, *resolved.parents))


def _dedupe_workspaces(ctx: RepoCycle) -> set[str]:
    """Close duplicate workspaces (lowest PID wins); returns surviving refs.

    ctx.names/cwds are machine-wide, so a workspace outside this repo is never grouped
    (same branch label in two repos must not read as a duplicate). Group key is the feature
    worktree path when the cwd is on one, else the name (names truncate at 30 chars).
    """
    feature_wt_paths = {wt.path.resolve() for wt in ctx.wts if not wt.is_primary}
    own_roots = {ctx.repo_path.resolve()} | {wt.path.resolve() for wt in ctx.wts}
    groups: dict[object, list[str]] = {}
    for ref, ws_name in ctx.names.items():
        cwd = ctx.cwds.get(ref)
        if cwd is None or not _under(cwd, own_roots):
            continue
        key = cwd.resolve() if cwd.resolve() in feature_wt_paths else ws_name
        groups.setdefault(key, []).append(ref)
    keep_refs: set[str] = set()
    for refs in groups.values():
        refs_sorted = sorted(refs, key=lambda r: int(r.split(":")[1]))
        keep_refs.add(refs_sorted[0])
        keep_name = ctx.names.get(refs_sorted[0], refs_sorted[0])
        for extra in refs_sorted[1:]:
            _out(f"  {verb('duplicate')} {ctx.names.get(extra, extra)} → {extra}  (keeping {keep_name})")
            if not ctx.dry:
                cmux_close_workspace_best_effort(extra)
    return keep_refs


def _refresh_tracked_pills(ctx: RepoCycle, keep_refs: set[str]) -> tuple[bool, list, list]:
    tracked_kept = [(ref, pr, wt) for ref, (pr, wt) in ctx.tracked.items() if ref in keep_refs]
    mine_items = sorted((t for t in tracked_kept if t[1].author == ctx.self_user), key=lambda t: -t[1].number)
    others_items = sorted((t for t in tracked_kept if t[1].author != ctx.self_user), key=lambda t: -t[1].number)

    printed_refresh = False
    for group_label, group in (("mine", mine_items), ("coworkers", others_items)):
        header_printed = False

        def say(msg: str) -> None:
            nonlocal header_printed, printed_refresh
            if not header_printed:
                _out(f"  {dim(group_label)}")
                header_printed = True
            _out(msg)
            printed_refresh = True

        for ref, pr, wt in group:
            label = ctx.names.get(ref, ref)
            if rename_workspace_if_needed(ref, wt.workspace_name, label, dry=ctx.dry):
                say(f"    {verb('renamed')} {cyan(label)} → {cyan(wt.workspace_name)}")
                label = wt.workspace_name
            pref = ctx.prefs.get(pr.number)
            pr_payload = ctx.pr_payloads.get(pr.branch)
            if pr_payload and pr_payload.get("reusedBranch"):
                # reused branch: hide the merged PR's pills and never nudge
                blank: frozenset = frozenset()
                if ctx.pill_state.get(ref) != blank:
                    if not ctx.dry:
                        clear_pr_pills(ref)
                    say(
                        f"    {verb('suppressed')} {blue(f'#{pr.number}')} → "
                        f"{cyan(label)}  {dim('(branch reused — merged PR hidden)')}"
                    )
                    if not ctx.dry:
                        ctx.pill_state[ref] = blank
                continue
            desired = frozenset(status_pills(pr, wt, ctx.self_user, pref))
            changed = ctx.pill_state.get(ref) != desired
            if changed and not ctx.dry:
                apply_pills(ref, pr, wt, ctx.self_user, pref)
            if changed:
                op = " rebasing" if wt.rebasing else (" merging" if wt.merging else "")
                say(
                    f"    {verb('refreshed')} {blue(f'#{pr.number}')} → {cyan(label)}  "
                    f"[{issue_color(pr.display_issue)(pr.display_issue + op)}]"
                )
                if not ctx.dry:
                    ctx.pill_state[ref] = desired
            # nudge_issue already encodes the OPEN-only and mine-only gates
            if pr.nudge_issue:
                maybe_nudge(ref, _nudge_text(pr), ctx.dry, label, pref_key=pref_key(ctx.key, pr.number))
            _track_dev_done(ctx, ref, ctx.linear_blocks.get(pr.branch))
    return printed_refresh, mine_items, others_items


def _print_tracked_summary(ctx: RepoCycle, mine_items: list, others_items: list) -> None:
    for group_label, group in (("mine", mine_items), ("coworkers", others_items)):
        labels = sorted(ctx.names.get(ref, ref) for ref, _, _ in group)
        if labels:
            _out(f"  {verb('tracked')} {dim(group_label)}: {', '.join(cyan(lbl) for lbl in labels)}")


def _handle_orphans_and_close_stale(ctx: RepoCycle, keep_refs: set[str]) -> None:
    """Orphan pills only; a merged PR is the sole reaper of worktrees."""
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
    """Display only, deliberately no nudge: having no PR yet is the normal state of new work."""
    if _is_post_merge_stale(wt, ctx.merged_branches):
        _out(f"  {verb('orphan')} {dim(f'{ws_name} ({wt.branch}) merged — autoclose may handle')}")
        return
    if rename_workspace_if_needed(ref, wt.workspace_name, ws_name, dry=ctx.dry):
        _out(f"  {verb('renamed')} {cyan(ws_name)} → {cyan(wt.workspace_name)}")
        ws_name = wt.workspace_name
    behind_base = ctx.base_distance.get(wt.branch, 0)
    if not ctx.dry:
        cmux("set-status", ORPHAN_KEY, ORPHAN_ICON, "--workspace", ref, "--color", ORANGE, check=False)
        apply_wip_pill(ref, wt.dirty_count)
        apply_stale_pill(ref, behind_base)
    orphan_snap, tag = _orphan_snapshot(wt, behind_base)
    if ctx.pill_state.get(ref) != orphan_snap:
        _out(f"  {verb('refreshed')} {cyan(ws_name)} → {ref}  [{yellow(tag)}]")
        if not ctx.dry:
            ctx.pill_state[ref] = orphan_snap


_SPAWN_LOG = COCKPIT_HOME / "spawn.log"
_SPAWN_INFLIGHT_TTL_SECONDS = 600
_SPAWN_BACKOFF_CAP_SECONDS = 6 * 3600
_SPAWN_ADOPT_GRACE_SECONDS = 120.0


def _spawn_wait_seconds(launches: int) -> float:
    return min(_SPAWN_INFLIGHT_TTL_SECONDS * (1 << max(0, launches - 1)), _SPAWN_BACKOFF_CAP_SECONDS)


def _bg_spawn_pr(ctx: RepoCycle, repo_name: str | None, number: int, branch: str, *, review: bool) -> None:
    """Detached `cockpit new --pr`, run via `-m cockpit.cli` (a path launch would let cockpit.py shadow the package).
    The child's env drops every ticket credential: agents must not hold the REST keys."""
    key = f"spawn:{_nwo(ctx)}:{branch}"
    count_key = f"spawn-n:{_nwo(ctx)}:{branch}"
    last = ctx.pill_state.get(key)
    n = ctx.pill_state.get(count_key)
    launches = n if isinstance(n, int) else 0
    now = time.monotonic()
    if isinstance(last, float) and (now - last) < _spawn_wait_seconds(launches):
        return
    label = "bg-review" if review else "bg-spawn"
    if ctx.dry:
        _out(f"  [dry] {label} #{number} branch={branch}")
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
        _err(f"  {yellow('warn')} {label} #{number}: failed to launch spawn.py: {e}")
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
    _out(f"  {verb(label)} {bold(branch)}  #{number}" + (f"  {dim('(review)')}" if review else ""))


def _too_young_to_adopt(wt: Worktree, why: str) -> bool:
    """`cockpit new` creates the worktree before its workspace; adopting inside that window double-spawns.
    worktree_age_seconds is inf for an unstattable path, so errors fail open."""
    age = worktree_age_seconds(wt.path)
    if age >= _SPAWN_ADOPT_GRACE_SECONDS:
        return False
    _out(f"  {verb('skip')} {dim(f'{why} {wt.short} — worktree is {age:.0f}s old, still settling')}")
    return True


def _spawn_missing_workspaces(ctx: RepoCycle, repo_entry: dict) -> None:
    if not repo_entry.get("use_worktree", True):
        return
    repo_name = repo_entry.get("name")
    matched, skipped_self = match_worktrees(ctx.prs, ctx.wts, ctx.self_user)
    for pr in skipped_self:
        _bg_spawn_pr(ctx, repo_name, pr.number, pr.branch, review=False)
    tracked_pr_numbers = {pr.number for pr, _ in ctx.tracked.values()}
    for pr, wt in matched:
        if pr.number not in tracked_pr_numbers and not _too_young_to_adopt(wt, "pr-spawn"):
            spawn_pr_workspace(
                pr,
                wt,
                self_user=ctx.self_user,
                pref=ctx.prefs.get(pr.number),
                dry=ctx.dry,
                strip_env=credential_env_names(ctx.cfg),
                deny=deny_tools(ctx.cfg, repo_entry),
            )
    if ctx.review_candidates:
        allow_dependabot = bool(repo_entry.get("dependabot"))
        allow_external = review_external(repo_entry)  # untrusted PR content must not reach an auto-spawned agent
        existing_branches = {w.branch for w in ctx.wts}
        for cand in ctx.review_candidates:
            if cand.author == ctx.self_user:
                continue
            if not allow_dependabot and is_dependabot(cand.author):
                continue
            if not allow_external and cand.author_association not in COLLABORATOR_ASSOCIATIONS:
                continue
            if cand.branch in existing_branches:
                continue
            _bg_spawn_pr(ctx, repo_name, cand.number, cand.branch, review=True)
    pr_branches = {pr.branch for pr in ctx.prs}
    my_prefix = f"{ctx.self_user}/"
    covered_paths = {p.resolve() for p in ctx.cwds.values()}
    # same-named workspace at another live path = cross-repo clash; dead cwds don't count
    name_to_paths: dict[str, set[Path]] = {}
    for ref, ws_name in ctx.names.items():
        cwd = ctx.cwds.get(ref)
        if cwd is not None and cwd.resolve().exists():
            name_to_paths.setdefault(ws_name, set()).add(cwd.resolve())
    for wt in ctx.wts:
        if not wt.branch.startswith(my_prefix) or wt.branch in pr_branches:
            continue
        if wt.path.resolve() in covered_paths:
            continue
        if _is_post_merge_stale(wt, ctx.merged_branches):
            _out(f"  {verb('skip')} {dim(f'orphan-spawn {wt.short} — branch {wt.branch} has merged PR')}")
            continue
        clash = name_to_paths.get(wt.workspace_name, set()) - {wt.path.resolve()}
        if clash:
            other = sorted(str(p) for p in clash)[0]
            _out(
                f"  {verb('skip')} "
                f"{dim(f'orphan-spawn {wt.workspace_name} — workspace name already used by {other}')}"
            )
            continue
        if _too_young_to_adopt(wt, "orphan-spawn"):
            continue
        spawn_orphan_workspace(
            wt,
            dry=ctx.dry,
            strip_env=credential_env_names(ctx.cfg),
            deny=deny_tools(ctx.cfg, repo_entry),
            review=head_is_foreign(wt.branch, ctx.repo_path, ctx.self_user),
        )


def _resolve_skill_prompt(name: str, repo_path: Path) -> str | None:
    """Global skills win over the managed repo's own."""
    rel = Path(".claude") / "skills" / name / "skill.md"
    if (Path.home() / rel).exists() or (repo_path / rel).exists():
        return f"/{name}"
    return None


def _run_repo_skills(repo_entry: dict, *, dry: bool, strip_env: Iterable[str], deny: Iterable[str]) -> None:
    repo_path = Path(repo_entry["path"]).expanduser().resolve()
    for skill in repo_entry.get("fast_skills") or []:
        prompt = _resolve_skill_prompt(skill, repo_path)
        if prompt is None:
            _out(f"  {yellow('skip')} fast_skill {skill!r}: skill.md not found")
            continue
        command = claude_command(prompt, print_mode=True, strip_env=strip_env, deny=deny)
        if dry:
            _out(f"  dry: {command} in {repo_path}")
            continue
        subprocess.run(command, shell=True, cwd=repo_path)  # noqa: S602  (claude_command shell-quotes the prompt)

    slow_skills = repo_entry.get("slow_skills") or []
    if slow_skills:
        try:
            existing = set(workspace_names().values())
        except CmuxUnavailable:
            return
    for skill in slow_skills:
        prompt = _resolve_skill_prompt(skill, repo_path)
        if prompt is None:
            _out(f"  {yellow('skip')} slow_skill {skill!r}: skill.md not found")
            continue
        ws_name = f"skill-{skill}"
        if ws_name in existing:
            continue
        initial, followup = split_prompt_prefix(prompt)
        if dry:
            extra = f" + followup {followup!r}" if followup else ""
            _out(
                f"  dry: spawn workspace {ws_name!r} with "
                f"{claude_command(initial, strip_env=strip_env, deny=deny)!r}{extra}"
            )
            continue
        ref = spawn_workspace(ws_name, repo_path, claude_command(initial, strip_env=strip_env, deny=deny))
        if ref is not None and followup:
            deliver_followup(ref, followup, cwd=repo_path)


def _pile_workspace_pending(ctx: RepoCycle, owned: set[str]) -> bool:
    """A fold-bound PR has a worktree but no live workspace yet (spawn runs after this pass)."""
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
    roots = {ctx.repo_path.resolve()} | {wt.path.resolve() for wt in ctx.wts}
    return [ref for ref in keep_refs if (cwd := ctx.cwds.get(ref)) is not None and _under(cwd, roots)]


def _apply_repo_colors(ctx: RepoCycle, repo_entry: dict, keep_refs: set[str]) -> None:
    color = repo_entry.get("sidebar_color")
    if not color or ctx.dry:
        return
    for ref in _repo_owned_refs(ctx, keep_refs):
        if ctx.pill_state.get(f"color:{ref}") != color:
            set_workspace_color(ref, color)
            ctx.pill_state[f"color:{ref}"] = color


def _stack_group_name(tip: Worktree, size: int) -> str:
    return f"{tag_workspace_name(tip.label, tip.sidebar_tag)} ({size})"


def _review_bucket_key(repo_entry: dict) -> str:
    """An org is one review queue across its repos; an org-less repo is its own bucket."""
    return str(repo_entry.get("org") or repo_entry.get("name") or "")


def _fold_tag(cfg: dict, repo_entry: dict) -> str:
    """The bucket's sidebar_tag with the per-repo `{repo}` token stripped; read from the org block, not the merged repo."""
    org = repo_entry.get("org")
    block = (cfg.get("orgs") or {}).get(org) if org else repo_entry
    tag = (block or {}).get("sidebar_tag")
    return tag.replace(REPO_TAG_TOKEN, "").strip() if isinstance(tag, str) else ""


def _review_group_name(key: str, size: int, tag: str = "") -> str:
    return f"{tag or key} reviews ({size})"


def _snoozed_group_name(key: str, size: int, tag: str = "") -> str:
    return f"{tag} 💤 ({size}) {key}" if tag else f"💤 ({size}) {key}"


@dataclass
class ReviewFolds:
    """Cross-repo accumulator for the trailing folds; `partial` means a repo didn't contribute, so an absent bucket is "not asked", not "empty"."""

    buckets: dict[str, list[str]] = field(default_factory=dict)
    snoozed: dict[str, list[str]] = field(default_factory=dict)
    tags: dict[str, str] = field(default_factory=dict)
    snoozed_tags: dict[str, str] = field(default_factory=dict)
    snoozed_buckets: dict[str, str] = field(default_factory=dict)
    owned: set[str] = field(default_factory=set)
    partial: bool = False


def _sync_group(group: WorkspaceGroup, name: str, refs: list[str], owned: set[str]) -> None:
    if group.name != name:
        rename_workspace_group(group.ref, name)
    rename_group_anchor(group.anchor, name)
    for ref in refs:
        if ref not in group.members:
            add_to_workspace_group(group.ref, ref)
    for ref in group.members:
        if ref in owned and ref not in refs:  # a hand-added foreign member is the user's business
            remove_from_workspace_group(ref)


def _dissolve(group: WorkspaceGroup, owned: set[str]) -> None:
    ungroup_workspaces(group.ref)
    if group.anchor and group.anchor not in owned:
        cmux_close_workspace_best_effort(group.anchor)
    _out(f"  {verb('ungrouped')} {cyan(group.name)}")


def _reconcile_sidebar_groups(ctx: RepoCycle, keep_refs: set[str], folds: ReviewFolds | None = None) -> None:
    """One stack group per PR chain; collects coworker and snoozed PRs into `folds`.
    Precedence on overlap: stacks, snoozed, reviews. A chain with a snoozed tip joins the snoozed pile whole
    (only when `folds` exists to receive it)."""
    if ctx.dry:
        return
    owned = set(_repo_owned_refs(ctx, keep_refs))
    if folds is not None and _pile_workspace_pending(ctx, owned):
        folds.partial = True
    if not owned:
        return
    tracked = {pr.branch: (ref, wt) for ref, (pr, wt) in ctx.tracked.items() if ref in owned and pr.branch}

    desired: list[tuple[str, list[str]]] = []
    stacked: set[str] = set()
    snoozed_chains: list[str] = []
    for chain in find_stacks(ctx.prs):
        present = [pr for pr in chain if pr.branch in tracked]
        if len(present) < 2:
            continue
        # chains are root-first, so the last member is the tip: it names and leads the group
        ordered = [tracked[pr.branch] for pr in (present[-1], *present[:-1])]
        refs = [ref for ref, _ in ordered]
        stacked.update(refs)
        if folds is not None and (ctx.prefs.get(present[-1].number) or NudgePref()).snoozed:
            snoozed_chains.extend(refs)
            continue
        desired.append((_stack_group_name(ordered[0][1], len(refs)), refs))

    if folds is not None:
        folds.owned |= owned

        def _pile(pick: Callable[[PR], bool], taken: set[str]) -> list[str]:
            return [
                ref
                for ref, (pr, _wt) in sorted(ctx.tracked.items(), key=lambda kv: kv[1][0].number)
                if ref in owned and ref not in taken and pick(pr)
            ]

        snoozed = snoozed_chains + _pile(lambda pr: bool((ctx.prefs.get(pr.number) or NudgePref()).snoozed), stacked)
        bucket = _review_bucket_key(ctx.repo_entry)
        tag = _fold_tag(ctx.cfg, ctx.repo_entry)
        folds.tags[bucket] = tag
        repo_key = str(ctx.repo_entry.get("name") or ctx.name)
        folds.snoozed_tags[repo_key] = tag
        folds.snoozed_buckets[repo_key] = bucket
        folds.snoozed.setdefault(repo_key, []).extend(snoozed)
        folds.buckets.setdefault(bucket, []).extend(_pile(lambda pr: not pr.mine, stacked | set(snoozed)))

    all_groups = [g for g in list_workspace_groups() if g.icon not in (REVIEW_GROUP_ICON, SNOOZE_GROUP_ICON)]
    mine = [g for g in all_groups if owned & set(g.members)]
    # a group headed by one of our own workspaces swallows that row: dissolve it and rebuild on a throwaway anchor
    groups = [g for g in mine if g.anchor not in owned]
    # a stack group left with only its anchor overlaps no repo, so nobody would reclaim it
    strays = [
        g for g in all_groups if g not in mine and g.icon == STACK_GROUP_ICON and set(g.members) <= {g.anchor}
    ]

    matched: set[str] = set()
    for name, refs in desired:
        group = _match_stack_group(groups, refs, matched)
        if group is None:
            if create_workspace_group(name, refs, icon=STACK_GROUP_ICON) is not None:
                _out(f"  {verb('grouped')} {cyan(name)} {dim(' → '.join(refs))}")
            continue
        matched.add(group.ref)
        _sync_group(group, name, refs, owned)
    for group in mine + strays:
        if group.ref not in matched:
            _dissolve(group, owned)


# (bucket attr, tag attr, icon, namer); reviews sit above the snoozed folds of the same org
_TRAILING_FOLDS: tuple[tuple[str, str, str, Callable[[str, int, str], str]], ...] = (
    ("buckets", "tags", REVIEW_GROUP_ICON, _review_group_name),
    ("snoozed", "snoozed_tags", SNOOZE_GROUP_ICON, _snoozed_group_name),
)
_TRAILING_ICONS = frozenset(icon for *_, icon, _ in _TRAILING_FOLDS)
_FOLD_RECORD_PREFIX = "fold:"


def _fold_record_key(icon: str, bucket: str) -> str:
    return f"{_FOLD_RECORD_PREFIX}{icon}:{bucket}"


def restore_trailing_folds(pill_state: dict, *, dry: bool = False) -> None:
    """Fast-tick replay of the folds the slow pass recorded in pill_state; it can only create, never dissolve.
    A failed group read (None) or no live refs means give up; a live same-icon group sharing a member means present."""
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
        _out(f"  {verb('regrouped')} {cyan(name)} {dim(' → '.join(refs))}")
    lift_loose_workspaces(_TRAILING_ICONS)


def _reconcile_review_groups(folds: ReviewFolds, *, dry: bool, pill_state: dict | None = None) -> None:
    """Cross-repo fold of each org's coworker PRs and each repo's snoozed PRs into trailing, born-collapsed groups.
    `folds.partial` suspends every dissolve and record retirement: an absent bucket is "not asked", not "empty"."""
    if dry:
        return
    live = list_workspace_groups()
    standing: list[tuple[tuple[str, int, str], str]] = []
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
            group = _match_stack_group([g for g in groups if g.anchor not in folds.owned], refs, matched)
            order = _fold_order(folds, attr, family, key)
            if group is None:
                created = create_workspace_group(name, refs, icon=icon, collapsed=True)
                if created is not None:
                    standing.append((order, created.ref))
                    _out(f"  {verb('grouped')} {cyan(name)} {dim(' → '.join(refs))}")
                continue
            matched.add(group.ref)
            _sync_group(group, name, refs, folds.owned)
            standing.append((order, group.ref))
        if folds.partial:
            continue
        if pill_state is not None:
            for stale in [
                k for k in pill_state if k.startswith(f"{_FOLD_RECORD_PREFIX}{icon}:") and k not in recorded
            ]:
                del pill_state[stale]
        for group in groups:
            if group.ref not in matched:
                _dissolve(group, folds.owned)
    for _order, ref in sorted(standing):  # each move-to-end lands below the previous one
        move_workspace_group_to_end(ref)
    if standing:
        lift_loose_workspaces(_TRAILING_ICONS)


def _fold_order(folds: ReviewFolds, attr: str, family: int, key: str) -> tuple[str, int, str]:
    bucket = folds.snoozed_buckets.get(key, key) if attr == "snoozed" else key
    return (bucket, family, key)


def _match_stack_group(groups: list[WorkspaceGroup], refs: list[str], matched: set[str]) -> WorkspaceGroup | None:
    """Match by member overlap, never name; the root's group wins."""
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
        ctx.repo_path, ctx.key, ctx.wts, ctx.merged_branches, ctx.cwds, prs=ctx.prs, prefs=ctx.prefs, dry=dry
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
        nwo=_nwo(ctx),
        repo_entry=repo_entry,
    )
    inbox.active |= active_ticket_ids((wt.branch for wt in ctx.wts), _delivered_ticket_ids(ctx))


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
    ctx = _prepare_cycle(repo_entry, self_user, cfg=cfg, pr_cache=pr_cache, pill_state=pill_state, dry=dry)
    if ctx is None:
        # a skipped repo leaves its buckets absent, which must not read as "empty"
        for acc in (folds, inbox, spawn_failures):
            if acc is not None:
                acc.partial = True
        return
    _write_pr_caches(ctx)
    # after a successful fetch, so an absent PR means closed, never "couldn't ask"
    if full_cycle and not ctx.dry:
        prune_closed_pr_caches(ctx.key, {p.number for p in ctx.prs}, {wt.branch for wt in ctx.wts})
    if spawn_failures is not None:
        spawn_failures.add(
            [_nwo(ctx), str(repo_entry.get("name") or "")],
            {p.number: (p.title, p.branch) for p in ctx.prs if p.state == "OPEN"},
            {wt.branch for wt in ctx.wts},
        )
    if inbox is not None:
        _collect_ticket_inbox(ctx, repo_entry, inbox)

    # tiers: cmux-only (pills/colors/dedup), workspace-capable (spawn/skills), backend-agnostic (the rest)
    workspaces_ready = has_workspace_backend() and ctx.workspace_state_ok
    if not ctx.headless:
        keep_refs = _dedupe_workspaces(ctx)
        printed_refresh, mine_items, others_items = _refresh_tracked_pills(ctx, keep_refs)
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
        ff_default_branch_worktrees(ctx.repo_path, ctx.wts, default=ctx.default_branch, dry=dry), dry=dry
    )
    if workspaces_ready:
        _run_repo_skills(
            repo_entry,
            dry=dry,
            strip_env=credential_env_names(ctx.cfg),
            deny=deny_tools(ctx.cfg, repo_entry),
        )


def _drain_close_requests(dry: bool) -> None:
    for path in daemon_signal.prune_stale():
        _out(f"  close request expired unsent: {path.name}")
    for path, req in daemon_signal.iter_pending():
        ok, blockers = teardown(req, dry=dry)
        if not dry:
            daemon_signal.record_result(req, ok=ok, blockers=blockers)
        if not ok:
            _err(f"  {verb('refused', color=yellow)} {req.name or req.ref}: " + "; ".join(blockers))
        if not dry:
            daemon_signal.pop(path)


def _reap_workspace_orphans(repos: list[dict], self_user: str, *, dry: bool) -> None:
    """Enqueue teardown of cockpit-owned workspaces (cwd under a registered repo) with no live worktree, when idle."""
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
            # sidebar_tag matters: the match is on workspace_name, so an untagged listing would read tagged workspaces as orphans
            for wt in worktrees_basic(
                repo_path, entry.get("branch_prefix", ""), entry.get("name", ""), entry.get("sidebar_tag", "")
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
        return f"{(self_user_for_host(host) if host else '') or self_user}/"

    def _owning_repo(cwd: Path | None) -> tuple[str, Path] | None:
        for parent in [cwd, *cwd.parents] if cwd is not None else []:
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
            _out(f"  {verb('defer')} {dim(f'reap workspace {label} ({ref}) — not idle (Claude mid-turn)')}")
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
        _out(
            f"  {verb('[dry] reap' if dry else 'reap')} "
            f"{dim(f'orphan workspace {label} ({ref}) — no matching worktree (cwd={cwd})')}"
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
            _out(f"  {dim(f'{self._label} took {time.monotonic() - self._started:.1f}s')}")
        self._label = ""


def _skip_line(what: str, e: Exception) -> None:
    _err(f"[{_ts()}] {yellow('skip')} {what}: {e}")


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
    """Serial pass over every managed repo. A scoped `only_repo` run still drains the close queue
    but skips the repo-spanning sweeps; `on_repo_done` and `on_progress` are display-only hooks."""
    ensure_state_dirs()
    repos = cfg.get("repos", [])
    if not repos:
        _out(f"  {yellow('no managed repos')} — register one via `cockpit new` in a git repo")
        return
    if only_repo is not None:
        want = Path(os.path.expanduser(only_repo)).resolve()
        repos = [e for e in repos if Path(os.path.expanduser(e["path"])).resolve() == want]
        if not repos:
            return
    else:
        # parked repos are dormant on the full cycle only; an explicit only_repo is a deliberate gesture
        hidden = load_hidden()
        repos = [e for e in repos if str(Path(os.path.expanduser(e["path"])).resolve()) not in hidden]
    _drain_close_requests(dry=dry)
    if only_repo is None and has_workspace_backend():
        try:
            close_gone_cwd_workspaces(dry=dry)
        except CmuxUnavailable as e:
            _skip_line("close_gone_cwd_workspaces: cmux unavailable", e)
    scoped = only_repo is not None
    folds = None if scoped else ReviewFolds()
    inbox = None if scoped else TicketInbox()
    spawn_failures = None if scoped else SpawnFailures()
    step = _StepClock(on_progress)
    for i, repo_entry in enumerate(repos, 1):
        step(f"{i}/{len(repos)} {repo_entry.get('name') or Path(repo_entry['path']).name}")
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
                full_cycle=not scoped,
            )
        except Exception as e:
            # any exception: PR text is author-controlled, one bad parse must not stop the other repos
            for acc in (folds, inbox, spawn_failures):
                if acc is not None:
                    acc.partial = True
            _err(f"[{_ts()}] cycle error for {repo_entry.get('name')}: {e}\n{traceback.format_exc()}")
        if on_repo_done is not None:
            try:
                on_repo_done()
            except Exception as e:  # a render hiccup can't stop the tick
                _skip_line(f"on_repo_done for {repo_entry.get('name')}", e)
    if inbox is not None:
        step("ticket inbox")
        try:
            publish_ticket_inbox(inbox, cfg, dry=dry)
        except (RuntimeError, subprocess.SubprocessError, OSError) as e:
            _skip_line("ticket inbox", e)
    if spawn_failures is not None:
        try:
            publish_spawn_failures(spawn_failures, dry=dry)
        except OSError as e:
            _skip_line("spawn failures", e)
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
            _skip_line("brief", e)
    if folds is not None and not _cache_only(cfg):
        step("sidebar folds")
        try:
            _reconcile_review_groups(folds, dry=dry, pill_state=pill_state)
        except CmuxUnavailable as e:
            _skip_line("_reconcile_review_groups: cmux unavailable", e)
    # cmux-only: its idle gate reads the `idle=` pill that only cmux's Stop hook writes
    if only_repo is None and not _cache_only(cfg):
        step("orphan reap")
        try:
            _reap_workspace_orphans(repos, self_user, dry=dry)
        except CmuxUnavailable as e:
            _skip_line("_reap_workspace_orphans: cmux unavailable", e)
    step.done()
