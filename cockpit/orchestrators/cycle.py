"""Per-repo reconciliation pipeline.

Composes gh + cmux + git + cache + footer + teardown wrappers into the
per-cycle sequence driven by `cockpit/cockpit.py`. The CLI entry points
(`--watch`) live in `cockpit.py`; everything between "read
config" and "next cycle" lives here.
"""

from __future__ import annotations

import functools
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
    read_workspace_groups,
    remove_from_workspace_group,
    rename_group_anchor,
    rename_workspace_group,
    rename_workspace_if_needed,
    rest_skip_reason,
    set_session_color,
    set_workspace_color,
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

# Cutoff for the *deep* merged-branches fetch that feeds the branch-ref reaper.
# Effectively unbounded so a branch whose worktree was removed long ago is still
# recognized as merged — the reaper has no 14-day autoclose window to lean on.
# `fetch_merged_branches` clamps the resulting date to `gh._SEARCH_EPOCH`. The
# page cap (1 000 PRs) still bounds the query; older merges reap on a later tick.
_DEEP_MERGED_CUTOFF_DAYS = 36500

# Max visible width of the single-ticket `devdone=` pill title, so a long ticket
# title (e.g. a Trello card name) can't widen the sidebar pill. The trailing "…"
# counts toward this, so the rendered string is never longer than this many chars.
_DEVDONE_TITLE_MAX = 15

# Nudge text per actionable issue. Author-mode by construction ("rebase and
# force-push") — `PR.nudge_issue` gates these to my own PRs, so a coworker's
# review worktree is never told to rewrite their branch.
#
# Its keys MUST cover `gh.ACTIONABLE_ISSUES` — that set decides *whether* a nudge
# fires and this dict decides what it says, so a member added there without an
# entry here reaches `_nudge_text` for a category it can't describe.
# `test_nudge_desc_covers_every_actionable_issue` pins the two together.
_NUDGE_DESC = {
    "comments": lambda pr: (
        f"{pr.unaddressed} unresolved review thread(s) — reply or push fixes"
    ),
    "ci": lambda pr: (
        f"CI is failing ({pr.ci}) — run `gh pr checks {pr.number}` and address it"
    ),
    "conflicts": lambda _pr: "merge conflicts vs base — rebase and force-push",
}


def _nudge_text(pr: PR) -> str:
    """The nudge line for `pr`'s actionable issue.

    Falls back to naming the bare category rather than raising: a `_NUDGE_DESC`
    miss means the two declarations drifted, and killing the slow tick mid-repo
    over undescribed-but-real work is the worse failure. The test above is what
    catches the drift.
    """
    desc = _NUDGE_DESC.get(pr.display_issue)
    detail = desc(pr) if desc else f"needs attention ({pr.display_issue})"
    return f"PR #{pr.number}: {detail}."


def _cache_only(cfg: dict) -> bool:
    """True when the cmux-only tier must be skipped — the backend isn't cmux.
    Drives `ctx.headless`; gates pills/colors/focus/nudges + the orphan-reaper
    only. Teardown and the workspace tier have their own gates (see `cycle_repo`).
    """
    return not is_cmux()


def maybe_nudge(
    ref: str,
    message: str,
    dry: bool,
    tag: str,
    *,
    pref_key: str | None = None,
) -> bool:
    """Nudge `ref` if idle; True iff the nudge was queued. The "nudged" line
    prints once the session takes it."""
    snippet = message if len(message) <= 60 else message[:57] + "..."

    def _report() -> None:
        print(
            f"  {verb('nudged', color=yellow)} {tag} → {ref}  {dim(snippet)}",
            flush=True,
        )

    return nudge_if_idle(
        ref,
        message,
        dry=dry,
        tag=tag,
        pref_key=pref_key,
        on_delivered=_report,
    )


def _linear_state_ttl_seconds(cfg: dict) -> float:
    """Backstop staleness for the cached Linear delivery block. A ticket can move
    into the dev-done state without its PR's `Linear:` footer changing, so the
    cache is refetched when the footer id-set changes OR when it ages past this.
    Defaults to three slow cycles; override with `linear_state_ttl_seconds`.
    """
    explicit = cfg.get("linear_state_ttl_seconds")
    if explicit is not None:
        return float(explicit)
    return 3 * float(cfg.get("slow_poll_interval_seconds", 300))


def _linear_identity_ttl_seconds(cfg: dict) -> float:
    """Cross-tick cache lifetime for the near-immutable Linear *identity* data the
    merge-transition path reads — the API key's `viewer` id and each team's
    workflow-state name→UUID map. Both change far less often than ticket states,
    so they're cached in `pill_state` rather than refetched every slow tick.
    Defaults to twelve slow cycles; override with `linear_identity_ttl_seconds`.
    """
    explicit = cfg.get("linear_identity_ttl_seconds")
    if explicit is not None:
        return float(explicit)
    return 12 * float(cfg.get("slow_poll_interval_seconds", 300))


def _provider(ctx: RepoCycle) -> TicketProvider | None:
    """The repo's ticket-provider strategy, or None for `tickets: none`."""
    return provider_for(ctx.cfg, ctx.repo_entry)


def _ticket_footer_ids(ctx: RepoCycle, pr: PR) -> list[str]:
    """The ids of the tickets `pr` *delivers*, per the repo's ticket provider.

    Linear → `Linear: [PE-1234](url)` footers; GitHub → `Closes #123` closing
    keywords (resolved against the repo's own nwo). Empty for `tickets: none`.
    The two providers share the block shape (`{"tickets": [{"id", "state"}]}`),
    so the rest of the prefetch/devdone/merge path is provider-neutral.
    """
    provider = _provider(ctx)
    if provider is None:
        return []
    return provider.parse_footers(pr.body, f"{ctx.owner}/{ctx.name}")


def _decide_linear_refetch(ctx: RepoCycle, pr: PR, now: float) -> tuple[str, object]:
    """Decide how `pr`'s ticket-delivery block resolves this cycle — pure, no
    network. Returns one of:

      * `("skip", None)`   — repo has no ticket provider; leave the block None so
        `write_pr_cache` leaves the field untouched.
      * `("carry", block)` — the prior snapshot's footer id-set is unchanged,
        still within the TTL backstop, and it carries the self-describing
        `provider` key; carry it forward verbatim. A pre-rename block with no
        `provider` key falls through to `build` so it's rewritten this cycle
        (else its Trello title-over-short-link handle stays wrong until TTL).
      * `("build", ids)`   — (re)build the block from freshly-fetched states for
        `ids` (the footer set, possibly empty), triggered by a footer change or a
        prior snapshot aged past the TTL.

    Reads the *prior* on-disk snapshot via `ctx.pr_payloads` (loaded before the
    write loop overwrites the file), so a re-link refreshes immediately and an
    independent state transition is caught within the TTL.
    """
    if _provider(ctx) is None:
        return "skip", None
    ids = _ticket_footer_ids(ctx, pr)
    prior_block = (ctx.pr_payloads.get(pr.branch) or {}).get("ticket")
    if prior_block:
        prior_ids = [t.get("id") for t in prior_block.get("tickets", [])]
        fresh = now - float(
            prior_block.get("fetched_at", 0)
        ) < _linear_state_ttl_seconds(ctx.cfg)
        if prior_ids == ids and fresh and "provider" in prior_block:
            return "carry", prior_block
    return "build", ids


def _prefetch_linear_blocks(ctx: RepoCycle) -> None:
    """Populate `ctx.linear_blocks` for every PR in one batched Linear round-trip
    per team, replacing a per-PR fan-out.

    Two passes: first decide each PR's outcome (`_decide_linear_refetch`, pure) —
    carrying unchanged blocks forward and collecting the union of ticket ids that
    need a fresh state across *all* PRs — then resolve that union with a single
    `fetch_ticket_states` (one query per team) and assemble the rebuilt blocks
    from it. So a repo's whole crop of due tickets costs one round-trip per team,
    not one per ticket; nothing due → no network. Caller gates `ctx.dry`.

    A third pass then stamps each ticket's web URL onto the resolved block
    (`_stamp_ticket_urls`) — network-free, so it runs on carried blocks too.

    Runs before the write loop's `write_pr_cache` calls so the decision still
    reads the prior on-disk snapshot, matching the old per-PR resolve ordering.
    """
    now = time.time()
    builds: list[tuple[str, list[str]]] = []  # (branch, footer ids) to rebuild
    due: set[str] = set()
    for pr in ctx.prs:
        outcome, data = _decide_linear_refetch(ctx, pr, now)
        if outcome == "carry":
            ctx.linear_blocks[pr.branch] = data  # type: ignore[assignment]
        elif outcome == "build":
            ids: list[str] = data  # type: ignore[assignment]
            builds.append((pr.branch, ids))
            due.update(ids)
        else:  # skip — repo has no ticket provider
            ctx.linear_blocks[pr.branch] = None
    if builds:
        states = _fetch_ticket_states(ctx, sorted(due)) if due else {}
        titles = _fetch_ticket_titles(ctx, sorted(due)) if due else {}
        provider = _provider(ctx)
        prov_name = provider.name if provider else ""
        for branch, ids in builds:
            tickets = [
                {"id": tid, "state": states.get(tid), "title": titles.get(tid)}
                for tid in ids
            ]
            # Embed the provider so a downstream reader (`ticket_pill_id`,
            # `ticket_display`) can pick Trello's handle-over-short-link display
            # without re-reading config — the block is self-describing.
            ctx.linear_blocks[branch] = {
                "tickets": tickets,
                "fetched_at": now,
                "provider": prov_name,
            }
    for pr in ctx.prs:
        _stamp_ticket_urls(ctx, pr)
        _stamp_ticket_done(ctx, pr)


def _stamp_ticket_urls(ctx: RepoCycle, pr: PR) -> None:
    """Fill each delivered ticket's `url` in `pr`'s resolved block, so a renderer
    can link the Ticket cell without resolving a URL itself.

    Three of the four providers can only *read* their URL out of the PR body's
    delivery footer — the workspace slug / site / card slug aren't derivable from
    the id — which is a `gh pr body` for anyone who doesn't already hold the body.
    The daemon does, every cycle, so it resolves the link here and the TUI reads
    a cached string. That is the same "only the daemon writes; renderers read"
    split every other cell follows, and it is what lets the Ticket cell carry a
    terminal hyperlink at render time.

    Deliberately outside the carry/build split and run on **every** PR: the parse
    is pure string work over a body the cycle already fetched, so stamping a
    *carried* block costs nothing and needs no forced rebuild — an upgrade, a
    re-aligned footer, or a URL that failed to resolve once all heal on the next
    cycle rather than waiting out `linear_state_ttl_seconds`. `url` is written
    even when it resolves to None, so a stale link can't outlive its footer (the
    same always-write rule the flat cells follow). `body` is passed explicitly so
    the leaf never falls back to its own fetch."""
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


def _fetch_ticket_states(ctx: RepoCycle, ids: list[str]) -> dict[str, str | None]:
    """Resolve `{id: dev-done-comparable state}` via the repo's provider strategy
    (`cockpit.lib.tickets`). Returns empty when the repo has no provider."""
    provider = _provider(ctx)
    if provider is None:
        return {}
    return provider.fetch_states(
        ids,
        repo_nwo=f"{ctx.owner}/{ctx.name}",
        repo_dir=str(ctx.repo_path),
        cfg=ctx.cfg,
        repo_entry=ctx.repo_entry,
    )


def _fetch_ticket_titles(ctx: RepoCycle, ids: list[str]) -> dict[str, str | None]:
    """Resolve `{id: human-title}` via the repo's provider strategy — the PR-cache
    enrichment the footer reads. Returns empty when the repo has no provider."""
    provider = _provider(ctx)
    if provider is None:
        return {}
    return provider.fetch_titles(
        ids,
        repo_nwo=f"{ctx.owner}/{ctx.name}",
        repo_dir=str(ctx.repo_path),
        cfg=ctx.cfg,
        repo_entry=ctx.repo_entry,
    )


def _track_dev_done(ctx: RepoCycle, ref: str, block: dict | None) -> None:
    """Toggle the `devdone=` pill from the resolved Linear-delivery `block`
    (`{"tickets": [{"id", "state"}], ...}` or None — stashed in
    `ctx.linear_blocks` by `_prefetch_linear_blocks`; no network here).

    The pill is raised — green — only when the PR delivers at least one ticket
    AND *every* delivered ticket is in the `linear_dev_done` workflow state
    (default "Dev Done"); the whole PR's scope is dev-complete. For a single
    ticket, shows the id (`PE-123`, `#45` — meaningful) — except Trello, whose id
    is an opaque short link, so it shows the card number (id fallback, truncated
    to `_DEVDONE_TITLE_MAX`). Several tickets show the `done/total` count. Cleared
    otherwise, so a ticket slipping back out of dev-done drops the pill. No-op in
    dry runs.
    """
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
        # Trello ids are opaque short links — show the card number (id fallback,
        # truncated so a long name can't widen the sidebar pill). Every other
        # provider's id is meaningful, so show it as-is.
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
    """Resolve a workspace ref to its Worktree via cwd → path lookup, then name."""
    cwd = cwds.get(ref)
    if cwd is not None and (wt := wt_by_path.get(cwd.resolve())) is not None:
        return wt
    return wt_by_name.get(ws_name)


def _orphan_snapshot(
    wt: Worktree, behind_base: int
) -> tuple[frozenset[tuple[str, str]], str]:
    """Pill-state snapshot + display tag for an orphan worktree."""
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
    """True if `wt`'s branch matches a merged PR whose head is still contained
    in HEAD, or that HEAD is behind — i.e. the merged work lives here and
    nothing has diverged onto a fresh lineage.

    Gated by reachability (`is_ancestor`), not commit count, so it stays True
    when the worktree pulled main on top of a squash-merge (the merge head
    remains an ancestor) yet flips False when the branch name was reused for new
    work after the old PR merged (the new HEAD no longer descends from the merge
    head). See `is_ancestor` for the full case table.
    """
    merged_head = merged_branches.get(wt.branch)
    if merged_head is None:
        return False
    return _holds_merged_work(wt.path, merged_head)


def _holds_merged_work(path: Path, merged_head: str) -> bool:
    """The merge head is in HEAD's history, or HEAD is behind it: a review
    worktree that never pulled the author's later pushes holds only merged
    commits. A reused branch carries commits outside the merge head, so neither
    holds."""
    return is_ancestor(path, merged_head) or head_contained_in(path, merged_head)


def _is_reused_branch_merge(wt: Worktree | None, pr: PR) -> bool:
    """True when `pr` is merged/closed but the worktree's HEAD has advanced past
    the PR's recorded head — the branch was reused for new local work, so the
    cached merged snapshot no longer describes this worktree.

    The display inverse of `_is_post_merge_stale`: that gate (keyed on the
    `merged_branches` map) decides autoclose; this one is keyed on the PR's own
    `head_oid`, so it also covers CLOSED-not-merged PRs, which never enter
    `merged_branches`. When the head SHA is unknown locally `is_ancestor`
    returns False — the same cold-repo false-negative autoclose accepts, here
    blanking a card that should briefly show the merged PR until the next fetch.

    Returns False when the head is unknown (`pr.head_oid` absent, e.g. an old
    cached PR pre-dating the field) so a real PR is never hidden.
    """
    if wt is None or not pr.head_oid:
        return False
    if str(pr.state).upper() not in ("MERGED", "CLOSED"):
        return False
    return not _holds_merged_work(wt.path, pr.head_oid)


def _is_orphan_main_sibling(wt: Worktree) -> bool:
    """True if `wt` is a non-trunk worktree fast-forwarded onto main with no
    local work left.

    After a feature PR squash-merges and the user pulls main, the original
    branch name is gone — `merged_branches` can't identify the worktree. The
    safe signal is "clean working tree AND no commits unique to HEAD vs
    `origin/<default>`". Caller must have already established
    `not wt.is_primary` and `wt.branch in MAIN_BRANCHES`.
    """
    if wt.dirty_count > 0:
        return False
    # unlanded == -1 means git failed; treat as "unknown, don't sweep".
    return wt.unlanded == 0


def _teardown_worktree(
    wt: Worktree,
    cwds: dict[str, Path],
    repo_path: Path,
    repo_name: str,
    *,
    dry: bool,
    delete_branch: bool = False,
) -> None:
    # Path match is the primary route; the fallback closes by workspace *name*,
    # which is `wt.workspace_name` (the branch label), not the dir basename.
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
    """Find the cmux workspace ref whose cwd matches `wt_path`.

    The workspace name can diverge from the worktree dir name (e.g. a
    ticket-named workspace rooted in a feature worktree), so name-based
    closing misses or hits the wrong workspace. Resolve by path instead.
    """
    target = wt_path.resolve()
    for ref, cwd in cwds.items():
        if cwd.resolve() == target:
            return ref
    return None


def _cached_linear_identity[T](
    ctx: RepoCycle, key: str, fetch: Callable[[], T | None]
) -> T | None:
    """Return a Linear identity value from `pill_state[key]` when still within the
    identity TTL, else call `fetch()` and cache a *truthy* result. A falsy/failed
    fetch isn't cached, so a transient failure retries next tick (never poisons
    the cache with None). Used for the merge-transition's near-immutable reads.
    """
    now = time.time()
    entry = ctx.pill_state.get(key)
    ttl = _linear_identity_ttl_seconds(ctx.cfg)
    if isinstance(entry, dict) and (now - float(entry.get("ts", 0))) < ttl:
        return cast("T | None", entry.get("value"))
    value = fetch()
    if value:
        ctx.pill_state[key] = {"value": value, "ts": now}
    return value


def _secret_fingerprint(*parts: str) -> str:
    """Non-secret sha256[:12] fingerprint of a *resolved* credential (plus any
    identity-scoping context like a Jira site), used to key identity caches.

    Fingerprinting the resolved value — not the env var *name* — is what keeps
    per-org credentials isolated: two repos whose `tickets.token_env` points at
    different env vars land in different `pill_state` slots, so org B never reads
    org A's viewer id (which would silently skip every one of its tickets, since
    the viewer gate could never match). Rotating a credential invalidates its
    entry for free, and the raw value is never stored.
    """
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:12]


def _cached_viewer_id(ctx: RepoCycle, api_key: str) -> str | None:
    """The API key's `viewer` id, cached across ticks, one slot per distinct
    key (see `_secret_fingerprint`)."""
    fp = _secret_fingerprint(api_key)
    return _cached_linear_identity(
        ctx, f"linear-viewer:{fp}", lambda: fetch_viewer_id(api_key=api_key)
    )


def _cached_team_states(ctx: RepoCycle, team_id: str, api_key: str) -> dict | None:
    """A team's workflow-state name→UUID map, cached across ticks (subsumes the
    old per-cycle dedupe — a same-tick second lookup is a cache hit). Keyed by
    team id alone: a Linear team UUID is globally unique, so it can't collide
    across workspaces."""
    return _cached_linear_identity(
        ctx,
        f"linear-team-states:{team_id}",
        lambda: fetch_team_states(team_id, api_key=api_key),
    )


def _cached_github_viewer(ctx: RepoCycle) -> str | None:
    """The authenticated `gh` user's login, cached across ticks like the Linear
    viewer id. The "only close my own issues" gate for the GitHub merge writer.
    Keyed globally (gh auth is process-wide), reusing the identity TTL cache."""
    return _cached_linear_identity(
        ctx,
        "github-viewer",
        lambda: github_viewer_login(repo_dir=str(ctx.repo_path)),
    )


def _update_branch_candidates(ctx: RepoCycle) -> list[tuple[PR, Worktree | None]]:
    """The PRs eligible for an auto branch-update, with their worktree if any.

    Scoped to the two *quiescent* states — approved, and snoozed — because both
    mean no one is mid-turn on the branch: an approved PR's work is done and
    waiting to merge, and a snooze is the user saying "not my turn". Anything
    else may have a session actively committing to it, and rewriting the head
    under a working agent is the failure this scoping avoids.

    Snoozed candidates are `mine`-gated by `update_branch_skip_reason` like
    every other one: the snoozed fold holds coworkers' PRs too (see the
    trailing-folds invariant), and their branches are not ours to rewrite.
    """
    out: list[tuple[PR, Worktree | None]] = []
    by_branch = {branch: wt for branch, (_pr, wt) in ctx.tracked.items()}
    for pr in ctx.prs:
        pref = ctx.prefs.get(pr.number)
        snoozed = bool(pref and pref.snoozed)
        if pr.review_decision != "APPROVED" and not snoozed:
            continue
        out.append((pr, by_branch.get(pr.branch)))
    return out


def _update_stale_branches(ctx: RepoCycle) -> None:
    """Opt-in: bring my own approved / snoozed PR branches up to date with their
    base, so a repo that requires up-to-date branches can merge them.

    One of the daemon's few sanctioned *writes*, and it follows the done-on-merge
    precedent exactly: opt-in (`update_stale_branches`), viewer-gated (`PR.mine`
    plus GitHub's own `viewerCanUpdateBranch`), idempotent, and logged.

    The update runs **server-side** via `updatePullRequestBranch` — the daemon
    never rebases in the worktree, so a conflicted update can't strand a
    `rebase-merge` state that would wedge teardown. `expected_head_oid` makes it
    a compare-and-swap, so a head that moved since this cycle's fetch fails the
    mutation instead of clobbering an unseen push.

    The marker is keyed by **head oid**, not just the PR number: a failed or
    superseded attempt must not retry forever, but a genuine new push (new head)
    is a new question and re-evaluates. `_is_post_merge_stale`'s `merged-done:`
    markers use the number alone because a merge happens once; a branch can go
    stale repeatedly.
    """
    if ctx.dry:
        return
    if not update_stale_branches(ctx.cfg, ctx.repo_entry):
        return
    method = update_branch_method(ctx.cfg, ctx.repo_entry)
    repo_dir = str(ctx.repo_path)
    nwo = f"{ctx.owner}/{ctx.name}"
    # Per-cycle, per-base-branch. Resolved lazily — only an APPROVED candidate
    # can lose an approval, so the common case makes no extra call at all.
    dismissal: dict[str, bool] = {}
    for pr, wt in _update_branch_candidates(ctx):
        marker = f"update-branch:{ctx.owner}/{ctx.name}:{pr.number}:{pr.head_oid}"
        if ctx.pill_state.get(marker):
            continue
        dismisses: bool | None = None
        if pr.review_decision == "APPROVED" and pr.base:
            if pr.base not in dismissal:
                ruleset = branch_dismisses_stale_reviews(
                    nwo, pr.base, repo_dir=repo_dir, host=ctx.host
                )
                # Fails CLOSED, unlike most of cockpit: "couldn't ask" must not
                # read as "safe", because being wrong here silently discards an
                # approval and costs a human a second review round. Only the
                # approved half pays it — a snoozed PR with no approval to lose
                # never consults this.
                dismissal[pr.base] = True if ruleset is None else ruleset
            dismisses = pr.dismisses_stale_reviews or dismissal[pr.base]
        reason = pr.update_branch_skip_reason(dismisses=dismisses)
        if reason:
            # Only the cases worth a line: a PR that simply isn't behind is the
            # overwhelmingly common one and would drown the log every tick.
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
            # Clear the marker so a transient failure retries next tick.
            ctx.pill_state.pop(marker, None)
            print(
                f"  {verb('update-branch', color=yellow)} #{pr.number}: "
                f"{detail or 'failed'} — will retry",
                flush=True,
            )
            continue
        print(
            f"  {verb('update-branch')} #{pr.number} {method.lower()}d onto "
            f"{pr.base or 'base'}",
            flush=True,
        )
        _sync_updated_worktree(wt, pr, prior_head, method)


def _sync_updated_worktree(
    wt: Worktree | None, pr: PR, prior_head: str, method: str
) -> None:
    """Reconcile the local worktree after a server-side branch update.

    Only REBASE needs this: it rewrites the head, so the checkout is diverged and
    `pull.ff = only` refuses to pull. MERGE just adds a commit, so the worktree
    fast-forwards on its own and this is a no-op.

    `resync_to_origin` refuses unless the tree is clean *and* HEAD is still
    `prior_head` — proof the worktree holds nothing origin didn't. A worktree
    that fails either test keeps its state and gets a line saying so, because
    the alternative is discarding local commits to tidy up a cosmetic
    divergence.
    """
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
    """Dispatch the opt-in done-on-merge writer to the repo's ticket provider —
    Linear (move the ticket to the terminal state), GitHub (close the issue),
    Jira (workflow transition), or Trello (move the card to the terminal list).
    All share the `_is_post_merge_stale` trigger and the `merged-done:` marker;
    `tickets: none` does nothing. The *one* sanctioned tracker write per provider.
    """
    if ctx.dry:
        return
    provider = _provider(ctx)
    if provider is None:
        return
    if provider.name == "linear":
        _transition_merged_linear(ctx)
    elif provider.name == "github":
        _transition_merged_github(ctx)
    elif provider.name == "jira":
        _transition_merged_jira(ctx)
    elif provider.name == "trello":
        _transition_merged_trello(ctx)


def _transition_merged_linear(ctx: RepoCycle) -> None:
    """Opt-in: move a merged PR's delivered Linear tickets to the configured
    terminal state (`linear_merge_done`, default "Done").

    This is the *one* place cockpit *writes* to Linear — every other Linear
    touch is read-only. It runs on the same `_is_post_merge_stale` signal
    `_maybe_autoclose` uses, but independently: a ticket moves to Done on merge
    even when teardown is held back (uncommitted work, unaddressed threads) — a
    merged PR means the work shipped regardless of leftover local state.

    Gates, all of which must hold:
      * `tickets.close_on_merge` enabled for this repo (per-repo over global);
      * the repo is Linear-configured (`tickets.keys`) and its API key env var
        (`tickets.token_env`, default `LINEAR_API_KEY`) set;
      * not a dry run.

    Per delivered ticket (read from the cached PR snapshot's `linear` block —
    the strict footer set, no extra network to discover them):
      * skip if already evaluated this daemon run (a `merged-done:` marker in
        `pill_state` — keeps a kept-but-merged worktree from re-querying every
        tick; the already-at-target check below is the cross-restart backstop);
      * skip unless the ticket is assigned to me (the API key's `viewer`, fetched
        lazily on the first real candidate and cached across ticks) — never move
        a teammate's ticket;
      * skip if it's already at the target state, or its state `type` is
        `canceled` (never resurrect a canceled ticket — note "Dev Done"/"Done"
        both have `type: completed`, so equality, not type, decides "already
        done");
      * otherwise resolve the target state's UUID for the ticket's team and fire
        the `issueUpdate` mutation.
    """
    if ctx.dry:
        return
    if not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    if not linear_team_keys(ctx.cfg, ctx.repo_entry):
        return
    api_key = linear_api_key(ctx.cfg, ctx.repo_entry)
    if not api_key:
        return

    target = linear_merge_done(ctx.cfg, ctx.repo_entry)
    target_cf = target.casefold()
    # Viewer id resolved lazily on the first real candidate ticket (cached across
    # ticks), so a repo with nothing eligible makes zero Linear calls per tick.
    viewer_id: str | None = None
    viewer_resolved = False

    for wt in ctx.wts:
        if wt.is_primary or wt.branch in MAIN_BRANCHES:
            continue
        if not _is_post_merge_stale(wt, ctx.merged_branches):
            continue
        payload = find_pr_payload(wt.branch, ctx.key)
        tickets = ((payload or {}).get("ticket") or {}).get("tickets") or []
        for entry in tickets:
            tid = entry.get("id")
            if not tid:
                continue
            marker = f"merged-done:{ctx.owner}/{ctx.name}:{tid}"
            if ctx.pill_state.get(marker):
                continue
            if not viewer_resolved:
                viewer_id = _cached_viewer_id(ctx, api_key)
                viewer_resolved = True
            if not viewer_id:
                # Can't confirm ownership → move nothing (fail-safe). No marker,
                # so a transient viewer-query failure retries next tick.
                continue
            meta = fetch_ticket_meta(tid, api_key=api_key)
            if not meta:
                continue  # transient failure → no marker, retry next tick
            # From here the ticket has been evaluated; mark it so a kept merged
            # worktree doesn't re-query every tick regardless of the outcome.
            ctx.pill_state[marker] = True
            if meta.get("assignee_id") != viewer_id:
                continue
            state_name = (meta.get("state") or "").casefold()
            if state_name == target_cf or meta.get("type") == "canceled":
                continue
            team_id = meta.get("team_id")
            if not team_id:
                continue
            states = _cached_team_states(ctx, team_id, api_key)
            state_id = (states or {}).get(target_cf)
            if not state_id:
                print(
                    f"  {verb('linear', color=yellow)} {dim(tid)}: "
                    f"target state {target!r} not found for its team — skipped",
                    flush=True,
                )
                continue
            if update_ticket_state(meta["id"], state_id, api_key=api_key):
                print(
                    f"  {verb('linear')} {tid} → {target} "
                    f"{dim(f'(merged {wt.short})')}",
                    flush=True,
                )
            else:
                # Mutation failed — clear the marker so a later tick retries.
                ctx.pill_state.pop(marker, None)
                print(
                    f"  {verb('linear', color=yellow)} {dim(tid)}: "
                    f"transition to {target!r} failed — will retry",
                    flush=True,
                )


def _transition_merged_github(ctx: RepoCycle) -> None:
    """Opt-in: close a merged PR's delivered GitHub issues — the analog of
    `_transition_merged_linear`, but the terminal action is `gh issue close`.

    Gates: `tickets.close_on_merge` (per-repo over global) and not dry (the
    dispatcher already checked `dry`). GitHub auto-closes same-repo issues
    referenced by a closing keyword on merge, so this mainly catches cross-repo
    refs and issues that were linked but not auto-closed.

    Per delivered issue (read from the cached PR snapshot — the strict closing
    set, no extra network to discover them):
      * skip if already evaluated this run (a `merged-done:` marker in
        `pill_state`, shared with the Linear writer — a repo is one provider);
      * skip unless the viewer (`gh` auth login, lazy + cached) is among the
        issue's assignees — never close a teammate's issue;
      * skip if it's already closed;
      * otherwise `gh issue close`. A failure clears the marker to retry.
    """
    if not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return

    nwo = f"{ctx.owner}/{ctx.name}"
    repo_dir = str(ctx.repo_path)
    viewer: str | None = None
    viewer_resolved = False

    for wt in ctx.wts:
        if wt.is_primary or wt.branch in MAIN_BRANCHES:
            continue
        if not _is_post_merge_stale(wt, ctx.merged_branches):
            continue
        payload = find_pr_payload(wt.branch, ctx.key)
        tickets = ((payload or {}).get("ticket") or {}).get("tickets") or []
        for entry in tickets:
            ref = entry.get("id")
            if not ref:
                continue
            marker = f"merged-done:{ctx.owner}/{ctx.name}:{ref}"
            if ctx.pill_state.get(marker):
                continue
            if not viewer_resolved:
                viewer = _cached_github_viewer(ctx)
                viewer_resolved = True
            if not viewer:
                # Can't confirm ownership → close nothing (fail-safe). No marker,
                # so a transient viewer-query failure retries next tick.
                continue
            issue = fetch_issue(ref, repo_nwo=nwo, repo_dir=repo_dir)
            if not issue:
                continue  # transient failure → no marker, retry next tick
            # Evaluated; mark so a kept merged worktree doesn't re-query each tick.
            ctx.pill_state[marker] = True
            if viewer not in (issue.get("assignees") or []):
                continue
            if issue.get("state") == "closed":
                continue  # already done
            if close_issue(ref, repo_nwo=nwo, repo_dir=repo_dir):
                print(
                    f"  {verb('github')} {ref} closed {dim(f'(merged {wt.short})')}",
                    flush=True,
                )
            else:
                # Close failed — clear the marker so a later tick retries.
                ctx.pill_state.pop(marker, None)
                print(
                    f"  {verb('github', color=yellow)} {dim(ref)}: "
                    f"close failed — will retry",
                    flush=True,
                )


def _cached_jira_viewer(
    ctx: RepoCycle, site: str, email: str, token: str
) -> str | None:
    """The authenticated Jira user's `accountId`, cached across ticks like the
    Linear/GitHub viewers — the "only transition my own issues" gate. Keyed by a
    non-secret fingerprint of the resolved token *plus* the site+email it
    authenticates against, so two orgs on separate Jira sites keep separate
    slots and a rotation invalidates the entry."""
    fp = _secret_fingerprint(token, site, email)
    return _cached_linear_identity(
        ctx,
        f"jira-viewer:{fp}",
        lambda: jira_fetch_myself(site_url=site, email=email, token=token),
    )


def _transition_merged_jira(ctx: RepoCycle) -> None:
    """Opt-in: transition a merged PR's delivered Jira issues to the terminal
    status (`jira_merge_done`, default "Done") — the Jira analog of
    `_transition_merged_linear`, the terminal action being a Jira workflow
    transition.

    Gates, all of which must hold: `close_on_merge` enabled (per-repo over
    global), a configured `site_url` + `email`, and the token env var
    (`tickets.token_env`, default `JIRA_API_TOKEN`) set. (The dispatcher already
    checked `dry`.)

    Per delivered issue (read from the cached PR snapshot — the strict footer
    set, no extra network to discover them):
      * skip if already evaluated this run (the shared `merged-done:` marker — a
        repo is one provider, so it can't collide with Linear/GitHub markers);
      * skip unless the issue is assigned to me (my `accountId`, lazy + cached) —
        never move a teammate's issue;
      * skip if it's already at the target status;
      * otherwise fire the transition. A failure clears the marker to retry.
    """
    if not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    site = jira_site_url(ctx.cfg, ctx.repo_entry)
    email = jira_email(ctx.cfg, ctx.repo_entry)
    token = jira_api_token(ctx.cfg, ctx.repo_entry)
    if not site or not email or not token:
        return

    target = jira_merge_done(ctx.cfg, ctx.repo_entry)
    target_cf = target.casefold()
    # Viewer id resolved lazily on the first real candidate (cached across ticks),
    # so a repo with nothing eligible makes zero Jira calls per tick.
    viewer: str | None = None
    viewer_resolved = False

    for wt in ctx.wts:
        if wt.is_primary or wt.branch in MAIN_BRANCHES:
            continue
        if not _is_post_merge_stale(wt, ctx.merged_branches):
            continue
        payload = find_pr_payload(wt.branch, ctx.key)
        tickets = ((payload or {}).get("ticket") or {}).get("tickets") or []
        for entry in tickets:
            key = entry.get("id")
            if not key:
                continue
            marker = f"merged-done:{ctx.owner}/{ctx.name}:{key}"
            if ctx.pill_state.get(marker):
                continue
            if not viewer_resolved:
                viewer = _cached_jira_viewer(ctx, site, email, token)
                viewer_resolved = True
            if not viewer:
                # Can't confirm ownership → move nothing (fail-safe). No marker,
                # so a transient viewer-query failure retries next tick.
                continue
            meta = jira_fetch_issue_meta(key, site_url=site, email=email, token=token)
            if not meta:
                continue  # transient failure → no marker, retry next tick
            # Evaluated; mark so a kept merged worktree doesn't re-query each tick.
            ctx.pill_state[marker] = True
            if meta.get("assignee_id") != viewer:
                continue
            if (meta.get("status") or "").casefold() == target_cf:
                continue  # already done
            if jira_transition_issue(
                key, target, site_url=site, email=email, token=token
            ):
                print(
                    f"  {verb('jira')} {key} → {target} {dim(f'(merged {wt.short})')}",
                    flush=True,
                )
            else:
                # Transition failed — clear the marker so a later tick retries.
                ctx.pill_state.pop(marker, None)
                print(
                    f"  {verb('jira', color=yellow)} {dim(key)}: "
                    f"transition to {target!r} failed — will retry",
                    flush=True,
                )


def _cached_trello_viewer(ctx: RepoCycle, key: str, token: str) -> str | None:
    """The authenticated Trello member's id, cached across ticks like the
    Linear/GitHub/Jira viewers — the "only move my own cards" gate. Keyed by a
    non-secret fingerprint of the resolved key+token pair, so two orgs on
    separate Trello accounts keep separate slots and a rotation invalidates the
    entry (the raw values are never stored in `pill_state`)."""
    fp = _secret_fingerprint(key, token)
    return _cached_linear_identity(
        ctx,
        f"trello-viewer:{fp}",
        lambda: trello_fetch_myself(key=key, token=token),
    )


def _transition_merged_trello(ctx: RepoCycle) -> None:
    """Opt-in: move a merged PR's delivered Trello cards to the terminal list
    (`trello_merge_done`) — the Trello analog of `_transition_merged_jira`,
    the terminal action being a card move to another board column.

    Gates, all of which must hold: `close_on_merge` enabled (per-repo over
    global), a configured `merge_done_list` (no default — an unset value leaves
    the move off), and both credential env vars (`tickets.key_env` /
    `tickets.token_env`, defaults `TRELLO_API_KEY` / `TRELLO_API_TOKEN`) set.
    (The dispatcher already checked `dry`.)

    Per delivered card (read from the cached PR snapshot — the strict footer set,
    no extra network to discover them):
      * skip if already evaluated this run (the shared `merged-done:` marker — a
        repo is one provider, so it can't collide with the other providers');
      * skip unless I'm a member of the card (my member id, lazy + cached) —
        never move a teammate's card;
      * skip if it's already on the target list;
      * otherwise fire the move. A failure clears the marker to retry.
    """
    if not ticket_close_on_merge(ctx.cfg, ctx.repo_entry):
        return
    target = trello_merge_done(ctx.cfg, ctx.repo_entry)
    if not target:
        return
    api_key = trello_api_key(ctx.cfg, ctx.repo_entry)
    api_token = trello_api_token(ctx.cfg, ctx.repo_entry)
    if not api_key or not api_token:
        return

    target_cf = target.casefold()
    # Viewer id resolved lazily on the first real candidate (cached across ticks),
    # so a repo with nothing eligible makes zero Trello calls per tick.
    viewer: str | None = None
    viewer_resolved = False

    for wt in ctx.wts:
        if wt.is_primary or wt.branch in MAIN_BRANCHES:
            continue
        if not _is_post_merge_stale(wt, ctx.merged_branches):
            continue
        payload = find_pr_payload(wt.branch, ctx.key)
        tickets = ((payload or {}).get("ticket") or {}).get("tickets") or []
        for entry in tickets:
            ref = entry.get("id")
            if not ref:
                continue
            marker = f"merged-done:{ctx.owner}/{ctx.name}:{ref}"
            if ctx.pill_state.get(marker):
                continue
            if not viewer_resolved:
                viewer = _cached_trello_viewer(ctx, api_key, api_token)
                viewer_resolved = True
            if not viewer:
                # Can't confirm ownership → move nothing (fail-safe). No marker,
                # so a transient viewer-query failure retries next tick.
                continue
            meta = trello_fetch_card_meta(ref, key=api_key, token=api_token)
            if not meta:
                continue  # transient failure → no marker, retry next tick
            # Evaluated; mark so a kept merged worktree doesn't re-query each tick.
            ctx.pill_state[marker] = True
            if viewer not in (meta.get("members") or []):
                continue
            if (meta.get("list") or "").casefold() == target_cf:
                continue  # already done
            if trello_move_card(ref, target, key=api_key, token=api_token):
                print(
                    f"  {verb('trello')} {ref} → {target} "
                    f"{dim(f'(merged {wt.short})')}",
                    flush=True,
                )
            else:
                # Move failed — clear the marker so a later tick retries.
                ctx.pill_state.pop(marker, None)
                print(
                    f"  {verb('trello', color=yellow)} {dim(ref)}: "
                    f"move to {target!r} failed — will retry",
                    flush=True,
                )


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
    """Remove worktrees + workspaces for merged branches that are clean.

    Removes any merged branch (mine or coworker's) when the worktree is clean.
    Coworker worktrees are safe to clean since they can be re-created from the
    merged PR if needed.

    Authoritative merge signal: `gh pr list --state merged` (via
    `merged_branches`), which maps each branch to the `headRefOid` it pointed at
    when merged. A branch being *present* in that map is not enough — a branch
    name reused for new work after its old PR merged (delete-and-recreate, or a
    reset onto a different lineage) is still listed, and tearing it down nukes a
    worktree the user just created. Gate on `_is_post_merge_stale` instead: tear
    down only worktrees whose HEAD still descends from the recorded merge head;
    a reused branch on a fresh lineage does not, so it survives.

    That reachability gate cannot prove "branch work is in main" for squash- or
    rebase-merges (the resulting SHAs differ) — but it does not need to. It asks
    the answerable question, "is the merge head still in this worktree's
    history", which stays True after a squash-merge + `git pull` main (the merge
    head remains an ancestor) and only goes False when the branch diverged onto
    a fresh lineage. So the squash-then-pull-main worktree still cleans up.

    Smart-skip on PR signals the author likely still wants to revisit before
    cleanup: draft, CI not passing, or unaddressed review threads. Mute and
    snooze do not hold: they only silence nudges. `git worktree lock` is the hold.

    Teardown delegates to `orchestrators.teardown.teardown` (forced=True since we've
    already validated merge-state-clean above).

    A merged PR is the *only* trigger that reaches teardown here — a worktree
    with no merged PR (research/planning, an open PR, a coworker branch with no
    PR) is never touched. Stale-but-merged worktrees are the sole auto-reap
    case; everything else lives until the user closes it (TUI `c`).
    """
    pr_by_branch = {pr.branch: pr for pr in (prs or [])}
    for wt in wts:
        if wt.is_primary:
            continue
        if wt.branch in MAIN_BRANCHES:
            if _is_orphan_main_sibling(wt) and not wt.locked:
                _teardown_worktree(wt, cwds, repo_path, repo_name, dry=dry)
            elif wt.dirty_count > 0 and not dry:
                # Held back by uncommitted work — new changes started on `main`
                # inside a merged worktree. No other refresh path covers main-
                # branch siblings (both pill loops skip MAIN_BRANCHES), so surface
                # a WIP pill here to explain why the workspace is being kept.
                ref = _workspace_ref_for_path(wt.path, cwds)
                if ref is not None:
                    apply_wip_pill(ref, wt.dirty_count)
            continue
        if not _is_post_merge_stale(wt, merged_branches):
            continue
        # Merged: the Linear dev-done pill raised while the PR was open is now
        # moot. The PR has left the tracked open-PR set, so `_track_dev_done`
        # won't run again to clear it on a kept workspace (live, the ticket has
        # usually moved to "Done" anyway, but don't depend on that) — clear it
        # here so a skipped teardown doesn't strand the pill.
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
            # A branch reused after its old PR merged: it still descends from the
            # recorded merge head (so `_is_post_merge_stale` says stale) but it
            # now carries live, unmerged work. Tearing it down here would fight
            # `_spawn_missing_workspaces`, which re-creates the worktree for the
            # open PR next cycle — a spawn/teardown loop. Agree with the manual
            # gate (`probe_blockers`' "PR #N is OPEN"), which `forced=True`
            # teardown would otherwise bypass.
            print(
                f"  {verb('autoclose')} "
                f"{dim(f'skipped (PR #{pr.number} open) {wt.short}')}",
                flush=True,
            )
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
                joined = ", ".join(reasons)
                print(
                    f"  {verb('autoclose')} {dim(f'skipped ({joined}) {wt.short}')}",
                    flush=True,
                )
                continue
        # Only a definite busy verdict defers: a shell-only workspace or a
        # non-cmux backend reads "not at rest" forever and must still close.
        busy = rest_skip_reason(merged_ref) if merged_ref is not None else None
        if busy in ("mid-turn", "awaiting permission"):
            print(
                f"  {verb('autoclose')} {dim(f'deferred ({busy}) {wt.short}')}",
                flush=True,
            )
            continue
        # Delete the local branch ref too, but only when HEAD sits at the merged
        # head with nothing on top. `_is_post_merge_stale` permits teardown when
        # the merge head is *any* ancestor of HEAD — that includes a branch the
        # user committed new (clean, unpushed) work onto after the merge. The
        # worktree removal alone leaves that work recoverable via the branch ref;
        # `git branch -D` would not, so keep the ref in that case.
        merged_head = merged_branches.get(wt.branch)
        delete_branch = merged_head is not None and not has_unique_commits(
            wt.path, merged_head
        )
        _teardown_worktree(
            wt, cwds, repo_path, repo_name, dry=dry, delete_branch=delete_branch
        )


def _branch_reap_reason(ctx: RepoCycle, branch: str, default: str | None) -> str | None:
    """Why `branch` is safe to delete, or None to keep it.

    Two safe cases, checked merged-first so a squash-merged branch whose remote
    was already deleted is still recognized (it would fail the "contained in
    default" test the no-remote path uses):

      - merged PR (all-time, via `merged_branches_deep`) with no commits on top
        of the recorded merge head. Mirrors the `has_unique_commits(wt.path,
        merged_head)` guard `_maybe_autoclose` applies before `git branch -D`: a
        branch reset/recreated onto a fresh lineage (commits not reachable from
        the merge head) reads > 0 and is kept.
      - no remote tracking ref AND no commits unique vs `origin/<default>` — the
        branch was never pushed and is fully contained in the default branch, so
        nothing is lost. A never-pushed branch WITH unique commits is work the
        user may not have backed up anywhere; it is kept (the "block" decision).

    Returns None on any git failure: `branch_commits_ahead` yields -1 (≠ 0) for
    an unknown merge-head SHA or bad ref, so an unverifiable branch is kept.
    """
    merged_head = ctx.merged_branches_deep.get(branch)
    if merged_head is not None:
        if branch_commits_ahead(ctx.repo_path, merged_head, branch) == 0:
            return "merged PR"
        return None
    if (
        not has_remote_branch(ctx.repo_path, branch)
        and default is not None
        and branch_commits_ahead(ctx.repo_path, f"origin/{default}", branch) == 0
    ):
        return "no remote, contained in default"
    return None


def _reap_branch_refs(ctx: RepoCycle) -> None:
    """Delete stale local branch refs that have no worktree and are provably safe.

    Closes the gap `_maybe_autoclose` leaves: it only iterates *existing*
    worktrees, so a branch whose worktree was already removed (manual `rm`, a
    prior teardown, an OS tmpdir wipe) keeps its dangling local ref forever. This
    pass enumerates every local branch (mine or coworker's — branch identity, not
    prefix, decides safety) and deletes the ones `_branch_reap_reason` clears.

    Always kept: `MAIN_BRANCHES` / the repo's default branch, any branch with a
    live worktree, any branch with an open PR, and anything whose safety can't be
    verified.

    Worktree-presence is read **fresh** here (`worktrees_basic`), NOT from the
    start-of-cycle `ctx.wts` snapshot — this is a destructive `git branch -D`
    decision, and it must not straddle two git reads taken at different instants.
    `git worktree add -b` creates the branch ref and the worktree atomically, so
    a fresh worktree read is guaranteed consistent with the fresh
    `list_local_branches` enumeration below: a branch visible to one is visible
    to the other. The snapshot broke that atomicity — `_spawn_missing_workspaces`
    runs earlier in the same `cycle_repo` and its detached `git worktree add`
    lands *after* the snapshot, so a brand-new never-pushed branch (trivially
    "no remote, contained in default") was invisible to `ctx.wts` and drew a
    `git branch -D` every spawn cycle (git refused it, kept the worktree, but
    the reap misfired). The snapshot's only claimed value — deferring a
    just-removed worktree's branch by one tick — is redundant: every case
    `_branch_reap_reason` clears is provably recoverable (in origin or merged
    history), so reaping it the same tick loses nothing. No double-delete.

    Runs every slow tick — worktree teardown is unconditional cockpit behavior,
    the same as `_maybe_autoclose`.
    """
    default = origin_head_branch(ctx.repo_path)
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
    """Fetch each distinct base branch once per repo, then compute and cache
    both rebase-staleness (`HEAD..<remote>/<base>`) and ahead-of-base
    (`<remote>/<base>..HEAD`) for each feature worktree.

    The base a worktree is measured against is its open PR's base branch
    (`pr_bases[branch]`, GraphQL `baseRefName`) when it has one, else the repo
    `default` (`origin/HEAD`) — so a PR targeting stage/prod is counted against
    that branch, not main. `base_remote` (default `origin`) is the remote half;
    a fork points it at `upstream` so a stale `origin/main` mirror doesn't
    inflate the count.

    Returns a `{branch: behind_count}` map for the caller (orphan pill
    staleness). A worktree with no resolvable base, or one whose base fails to
    fetch, gets an invalidated cache (-1) so stale readings don't survive; a
    fetch failure isolates to the worktrees on that base.

    `git fetch` is run with `--quiet` from the main repo path; refs are shared
    across worktrees, so fetching each base once per repo is sufficient.
    """
    feature = [w for w in wts if not w.is_primary]
    distances: dict[str, int] = {}
    if not feature:
        return distances
    pr_bases = pr_bases or {}

    def _invalidate(targets: list[Worktree]) -> None:
        for wt in targets:
            write_base_distance(wt.path, -1)
            write_base_ahead(wt.path, -1)

    # Group feature worktrees by the base branch they measure against, skipping
    # any with no resolvable base (no PR base and no repo default).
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
    """Per-repo, per-cycle context bundle. Mutable dicts (pill_state /
    pr_cache) are passed by reference and persist across cycles.
    """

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
    # False when the workspace-state fetch failed (limux degrade): cwds/names are
    # empty-but-unreliable, so the workspace-capable tier (spawn/skills) is skipped
    # to avoid re-spawning duplicates of live-but-unlisted workspaces.
    workspace_state_ok: bool = True
    # Hostname for every `gh api` call about this repo, "" for github.com. See
    # `gh.gh_env`: `api` ignores the cwd, so an unstated host answers on
    # github.com with an empty result set that reads as "no PRs".
    host: str = ""
    default_branch: str | None = None
    prefs: dict[int, NudgePref] = field(default_factory=dict)
    base_distance: dict[str, int] = field(default_factory=dict)
    pr_payloads: dict[str, dict] = field(default_factory=dict)
    review_candidates: list[OpenPRHead] = field(default_factory=list)
    # The repo's config.json entry — carries `tickets.keys` for the devdone gate.
    # Defaulted so existing RepoCycle(...) call sites and test stubs need no change.
    repo_entry: dict = field(default_factory=dict)
    # branch → resolved Linear-delivery block (or None) for this cycle, stashed by
    # _write_pr_caches. Read by _track_dev_done — NOT via ctx.pr_payloads, whose
    # pre-write snapshot wouldn't carry the freshly-resolved block (it'd lag a
    # cycle and miss the pill the cycle a footer first appears).
    linear_blocks: dict[str, dict | None] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """`owner/name`: the PR cache and nudge-pref key. The bare name alone
        is shared by a fork and its upstream, or one name in two orgs."""
        return f"{self.owner}/{self.name}"


def _repo_name_color(repo_entry: dict) -> Colorizer:
    """Colorizer for this repo's name in the cycle log — its `sidebar_color`
    (echoing the cmux sidebar tint) when set, else plain `bold`. The value is
    preflight-validated, so an unset/missing key is the only fallback case.
    """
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
    """Load every PR's nudge pref for this cycle, waking any expired snooze.

    A snooze (TUI `z`) says "I've read this — come back when it's my turn
    again", so unlike a mute it expires on an *event*, not a clock. Three events
    end it, all riding the PR fetch the cycle already made (waking costs no
    extra round-trip):

    - **review activity** — the pref records
      `wake_signature(total_from_others, review_decision)` at snooze time and any
      difference wakes it (someone commented, approved, or requested changes);
    - **new work** — `PR.nudge_issue` differs from the `wake_nudge` snapshot
      *and is non-empty*. The asymmetry is the point: CI going red after I
      snoozed is my turn again, whereas an issue I snoozed *on top of* (or one
      that resolves itself) must not wake anything — else snoozing a red-CI PR
      would wake on the very next tick, and a CI fix would wake me to nothing.
    - **a push to a PR I'm reviewing** — `PR.head_oid` differs from the
      `wake_head` snapshot, on a `not PR.mine` PR only. Snoozing a review is
      "I've left my notes, it's the author's turn"; them pushing is the answer
      to those notes, and nothing else reports it — new commits open no review
      thread, move no `reviewDecision`, and a coworker's PR has no
      `nudge_issue` at all (that field requires `mine`), so a review snooze was
      otherwise deaf to the one event it was waiting for. The `mine` gate is
      `total_from_others`' rule in the other dimension: my own pushes must not
      wake my own snooze. An empty snapshot on either side wakes nothing —
      absent is no baseline, not a change.

    It happens here, at the one point mute/snooze state is read per cycle, so
    every downstream consumer (`write_pr_cache`, `write_worktree_pr_cache`, the
    pills, the nudge gate, the sidebar fold) sees the woken pref in the same
    tick — a woken PR un-sinks, regains its 🔔, and nudges again together.

    The returned dict is keyed by PR number — unambiguous *within* one repo's
    cycle. The on-disk pref is keyed by `pref_key(repo_name, number)`: a bare
    number is shared across repos, so this loop used to wake another repo's
    same-numbered snooze on every tick (its `wake_on` describes a different PR).
    """
    prefs: dict[int, NudgePref] = {}
    woke: set[int] = set()
    for pr in prs:
        key = pref_key(repo_name, pr.number)
        pref = _load_nudge_pref(key)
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
    """Clear one snooze and say why. Mutates the caller's pref in place, so the
    rest of the cycle reads the woken value from the same object."""
    pref.snoozed = False
    pref.wake_on = ""
    pref.wake_nudge = ""
    pref.wake_head = ""
    save_pref(pref_key(repo_name, number), pref)
    print(f"  {verb('woke')} #{number} {dim(f'({reason})')}", flush=True)


def _wake_chains(
    repo_name: str, prs: list[PR], prefs: dict[int, NudgePref], woke: set[int]
) -> None:
    """Wake the rest of a stacked chain once any member of it has woken.

    A stack is one unit of attention: the TUI's `z` snoozes every member at once
    and both fold surfaces take the chain whole, banding it by its **tip**
    (`worktree_table._split_snoozed`, `_reconcile_sidebar_groups`). So a member
    that wakes on its own moves nothing — its row stays inside the shut fold
    while the tip is still snoozed, which is precisely how the comment that woke
    it goes unseen. Waking the chain is what keeps the pref store and the fold
    saying the same thing.

    The chain is `find_stacks`' derivation, the same one the sidebar folds on —
    nothing stored, and no extra round-trip: the PRs are the ones this cycle
    already fetched."""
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
    """Validate the repo, fetch wts/state/merged in parallel, fetch relevant PRs,
    print the cycle header. Returns None if the repo should be skipped this cycle.
    """
    repo_path = Path(os.path.expanduser(repo_entry["path"]))
    if not repo_path.is_dir():
        print(
            f"  {yellow('skip')} {repo_entry.get('name', repo_path.name)}: "
            f"path does not exist ({repo_path})",
            flush=True,
        )
        return None
    # Host resolved with owner/name, before the first `gh api` call of the
    # repo pass and before `self_user`: the login is per host, and reading
    # github.com's here would make every PR on an enterprise tenant read as a
    # coworker's.
    try:
        owner, name, host = repo_identity(repo_path)
    except RuntimeError as e:
        print(f"  {yellow('skip')} {repo_path}: {e}", flush=True)
        return None
    if host:
        self_user = self_user_for_host(host) or self_user

    # Drop admin entries for worktree dirs deleted out-of-band before we read
    # the list, so teardown/autoclose never act on a path that no longer exists.
    prune_worktrees(repo_path)

    headless = _cache_only(cfg)
    workspace_state_ok = True  # cleared by the limux degrade below; see the field
    with ThreadPoolExecutor(max_workers=4) as ex:
        wts_fut = ex.submit(
            worktrees,
            repo_path,
            repo_entry.get("branch_prefix", ""),
            repo_entry.get("name", ""),
            repo_entry.get("sidebar_tag", ""),
            repo_entry.get("sidebar_color") or "",
        )
        # cmux AND limux can list workspaces ('none' has no tool). Fetch the cwd
        # map on limux too — autoclose uses it to close the merged worktree's
        # workspace by ref in the same tick, not just remove the worktree.
        state_fut = ex.submit(workspace_state) if has_workspace_backend() else None
        merged_fut = ex.submit(
            fetch_merged_branches,
            owner,
            name,
            cutoff_days=int(cfg.get("autoclose_age_days", 14)),
            host=host,
        )
        # Unbounded merged map for the branch-ref reaper (`_reap_branch_refs`),
        # which sees branches whose worktrees were removed long before the
        # 14-day autoclose window. Fetched in parallel so it adds no latency.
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
                # cmux: the whole reconcile is workspace-centric — skip the repo.
                print(
                    f"  {yellow('skip')} {owner}/{name}: cmux unavailable: {e}",
                    flush=True,
                )
                return None
            # limux: a listing hiccup shouldn't skip the repo — degrade to empty
            # cwds (autoclose still reaps) and mark the inventory unreliable.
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

    # Pass every local feature branch (mine + coworker). The per-branch leg
    # in list_relevant_prs fetches any-state PRs so the cache refreshes after
    # OPEN→MERGED / OPEN→CLOSED — `is:open author:self` alone misses those.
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

    # When `review_prs` is set, also pull every other-authored open PR so the
    # spawn phase can create review worktrees for ones we don't track yet. The
    # daemon's normal query is `author:self` + per-worktree aliases, so without
    # this the daemon never sees a coworker's PR until a local worktree exists.
    # Gated on a workspace backend (cmux + limux), matching the spawn phase that
    # consumes it — `none` can't create the review workspace, so don't fetch.
    review_candidates: list[OpenPRHead] = []
    if repo_entry.get("review_prs") and has_workspace_backend():
        try:
            review_candidates = list_open_pr_heads(
                owner, name, host=host, self_user=self_user
            )
        except RuntimeError as e:
            print(
                f"  {yellow('warn')} {owner}/{name}: review_prs open-PR fetch "
                f"failed: {e}",
                file=sys.stderr,
                flush=True,
            )

    tracked = find_cockpit_workspaces(prs, wts, names=names, cwds=cwds)
    # Resolve nudge prefs once per cycle — the single point of mute-state I/O.
    # Everything downstream (write_pr_cache, write_worktree_pr_cache, apply_pills,
    # status_pills) reads from this dict. See AGENTS.md "PR cache writers".
    prefs = _resolve_prefs(f"{owner}/{name}", prs, repo_path)
    mine = sum(1 for pr in prs if pr.author == self_user)
    coworker_relevant = len(prs) - mine
    feature_wts = [w for w in wts if w.branch not in MAIN_BRANCHES]
    wip_count = sum(1 for w in feature_wts if w.dirty)
    ts = datetime.now().isoformat(timespec="seconds")
    print(
        f"{green(f'[{ts}]')} {_repo_name_color(repo_entry)(f'{owner}/{name}')}  "
        f"mine: {mine}  coworker-with-wt: {coworker_relevant}  "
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
    """Refresh base-distance cache + PR caches for the footer.

    Mirroring PR fields into flat cells lets the mod's band render fresh on a
    session's first draw without each field having to spawn its own `gh pr view` from cold.
    """
    # Build the branch→payload map once for the cycle's downstream consumers
    # (_refresh_tracked_pills reads `reusedBranch` from it), replacing a per-PR
    # find_pr_payload scan. The loader applies the same rank dedup, so this
    # pre-write snapshot matches what a post-write per-call lookup would return.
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
        write_git_state_cache(wt.path, wt.repo_name, wt.sidebar_tag, wt.sidebar_color)
    wt_by_branch = {wt.branch: wt for wt in ctx.wts}
    open_branches = {p.branch for p in ctx.prs if p.state == "OPEN"}
    # Resolve every PR's Linear-delivery block in one batched pass BEFORE the
    # write loop (each `write_pr_cache` overwrites the snapshot the refetch-vs-
    # carry-forward decision reads, so this must run against the old files).
    _prefetch_linear_blocks(ctx)
    for pr in ctx.prs:
        pref = ctx.prefs.get(pr.number)
        wt_opt = wt_by_branch.get(pr.branch)
        # None for no-provider repos → field untouched by write_pr_cache.
        ticket = ctx.linear_blocks.get(pr.branch)
        reused = _is_reused_branch_merge(wt_opt, pr)
        # The author's login only when this is someone else's PR (a coworker /
        # review PR) — empty for my own. Resolved here, the one place self_user
        # is known, and baked into the cache so the flat-cell republish paths
        # don't need it (see write_pr_cache's `other_author`).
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
        # The flat cells are keyed by worktree, so a PR with no local worktree
        # has nowhere to write and nothing that would read it — no row, no
        # session, no statusline. Its JSON snapshot is still on disk for every
        # decision the cycle makes.
        if wt_opt is None:
            continue
        if reused:
            # Branch reused for new local work after this PR merged/closed —
            # show no PR. Only clear the cells when no live open PR shares the
            # branch; otherwise that PR's own iteration writes them (and
            # `_pr_payload_rank` resolves the card to the open PR).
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
    # After the live snapshots are on disk, drop any superseded snapshot
    # sharing a branch (reused branch: old merged PR alongside the live one)
    # so the flat cells resolve deterministically.
    drop_bare_name_pr_caches(ctx.owner, ctx.name)
    prune_superseded_pr_caches(ctx.key)
    # Reload after the writes so downstream consumers see this tick's freshly
    # computed `reusedBranch` flags and the post-prune winners (the pre-write
    # snapshot at the top still serves the dry-run early return above).
    ctx.pr_payloads = load_pr_payloads_by_branch(ctx.key)


def _dedupe_workspaces(ctx: RepoCycle) -> set[str]:
    """Close duplicate cmux workspaces, keeping the lowest-PID per group.
    Returns the surviving refs.

    `ctx.names`/`ctx.cwds` are the GLOBAL cmux workspace state (every repo
    watched, not just this one) — `workspace_state()` is refetched per-repo but
    returns the same whole-machine snapshot every time. A workspace whose cwd
    doesn't resolve under THIS repo (a different repo entirely, or unresolvable)
    is excluded from grouping altogether: it must never fall back to the
    name-key group, or two repos with the same branch label (workspace names
    are bare branch labels, no repo prefix — see `wt.workspace_name`) collide on
    that key and a live, unrelated workspace from the other repo gets closed as
    a "duplicate".

    Group key is the workspace's live feature-worktree path when it sits on one,
    else its name. A workspace correctly rooted on its own worktree is the
    canonical workspace for that worktree — never a duplicate of a same-named
    workspace on a DIFFERENT worktree. `workspace_name` truncates to 30 chars,
    so two long branches sharing a 30-char prefix collide (dependabot
    `json5-1.0.2` vs `json5-and-laravel-mix-…` both → `[beta]
    dependabot-npm-and-yarn-json5-`); name-keying closed one every cycle, the
    matched-PR spawn re-created it next cycle, churning spawn→close→respawn.
    Path-keying stops that while still deduping true duplicates: same-worktree
    double-spawns (same OR different name) share the path key, and workspaces
    with no live worktree (but still rooted somewhere under this repo) fall
    back to the name key.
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
    # Root-membership test mirrors `_repo_owned_refs`: repo_path plus every
    # `git worktree list` path for this repo (primary included — that command
    # reports every worktree tied to this repo, even a bare repo's siblings
    # living outside `repo_path`). A cwd under none of these belongs to some
    # other watched repo (or is unresolvable).
    own_roots = {ctx.repo_path.resolve()} | {wt.path.resolve() for wt in ctx.wts}

    def _is_own_repo(cwd: Path) -> bool:
        resolved = cwd.resolve()
        return any(parent in own_roots for parent in (resolved, *resolved.parents))

    def _group_key(ref: str, ws_name: str) -> object:
        cwd = ctx.cwds.get(ref)
        if cwd is not None and cwd.resolve() in feature_wt_paths:
            return cwd.resolve()
        return ws_name

    groups: dict[object, list[str]] = {}
    for ref, ws_name in ctx.names.items():
        cwd = ctx.cwds.get(ref)
        if cwd is None or not _is_own_repo(cwd):
            # Missing cwd, or resolves outside this repo entirely — belongs to
            # another repo (or is unresolvable). Never group it by name, so it
            # can never masquerade as a duplicate of one of ours.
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
    """Refresh PR-pill state for tracked workspaces, nudge actionable issues.

    Returns (printed_refresh, mine_items, others_items). Items are reused by
    the post-loop summary printer.
    """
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
        group_header_printed = False
        for ref, pr, wt in group:
            # `label` is the workspace's *current* cmux name; `wt.workspace_name`
            # is the `[<repo>] <branch>` name we re-assert it to.
            label = ctx.names.get(ref, ref)
            if rename_workspace_if_needed(ref, wt.workspace_name, label, dry=ctx.dry):
                if not group_header_printed:
                    print(f"  {dim(group_label)}", flush=True)
                    group_header_printed = True
                print(
                    f"    {verb('renamed')} {cyan(label)} → {cyan(wt.workspace_name)}",
                    flush=True,
                )
                printed_refresh = True
                label = wt.workspace_name  # corrected name for this cycle's log lines
            pref = ctx.prefs.get(pr.number)
            pr_payload = ctx.pr_payloads.get(pr.branch)
            if pr_payload and pr_payload.get("reusedBranch"):
                # Branch reused for new local work after its PR merged/closed —
                # clear the stale merged pills so the card shows no PR, and skip
                # nudging (a merged PR is never actionable). The persisted flag
                # is the daemon's single reused-branch decision (see
                # `_write_pr_caches` / `write_pr_cache`).
                blank: frozenset = frozenset()
                changed = ctx.pill_state.get(ref) != blank
                if changed and not ctx.dry:
                    clear_pr_pills(ref)
                if changed:
                    if not group_header_printed:
                        print(f"  {dim(group_label)}", flush=True)
                        group_header_printed = True
                    print(
                        f"    {verb('suppressed')} {blue(f'#{pr.number}')} → "
                        f"{cyan(label)}  {dim('(branch reused — merged PR hidden)')}",
                        flush=True,
                    )
                    printed_refresh = True
                if changed and not ctx.dry:
                    ctx.pill_state[ref] = blank
                continue
            desired = frozenset(status_pills(pr, wt, ctx.self_user, pref))
            changed = ctx.pill_state.get(ref) != desired
            if changed and not ctx.dry:
                apply_pills(ref, pr, wt, ctx.self_user, pref)
            if changed:
                if not group_header_printed:
                    print(f"  {dim(group_label)}", flush=True)
                    group_header_printed = True
                op = " rebasing" if wt.rebasing else (" merging" if wt.merging else "")
                tag = pr.display_issue + op
                print(
                    f"    {verb('refreshed')} {blue(f'#{pr.number}')} → {cyan(label)}  "
                    f"[{issue_color(pr.display_issue)(tag)}]",
                    flush=True,
                )
                printed_refresh = True
            if changed and not ctx.dry:
                ctx.pill_state[ref] = desired
            # A merged/closed PR is never actionable: its CI, comments, and
            # conflicts can no longer be resolved, so nudging an idle session to
            # "fix CI" on it loops forever (the nudge never stops because the
            # state never changes). A merged PR can still be tracked here when
            # _maybe_autoclose kept its worktree (e.g. merged with red CI) — the
            # per-branch query refreshes any-state PRs into the cache. `nudge_issue`
            # encodes the OPEN-gate so the footer pill still shows the
            # merged-with-red-CI state for inspection, but no nudge fires; it is
            # also the single source the `pr-nudge` flat cell (TUI 🔔) reads, so
            # the bell never disagrees with whether a nudge would fire.
            #
            # `nudge_issue` encodes the mine-only gate too, so this loop's
            # `others_items` (coworker PRs — a `review_prs` auto-spawn or a
            # manual review checkout) never nudge: their CI, conflicts, and
            # review threads are the author's to fix, not mine.
            #
            # `auto_prompt: false` leaves a session blank until the user
            # types in it, so a nudge must not become its first prompt.
            actionable = bool(pr.nudge_issue)
            if actionable and (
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
                f"  {verb('tracked')} {dim(group_label)}: "
                f"{', '.join(cyan(lbl) for lbl in labels)}",
                flush=True,
            )


def _handle_orphans_and_close_stale(ctx: RepoCycle, keep_refs: set[str]) -> None:
    """Apply orphan pills to every surviving workspace whose worktree branch has
    no open PR. Worktrees are never closed here — a merged PR is the only reaper
    (`_maybe_autoclose`), so a research/planning worktree survives until the user
    closes it (TUI `c`). Every orphan — mine or a coworker's branch I'm reviewing
    locally — gets the pills and nothing else; see `_refresh_orphan` for why the
    push-or-close nudge that used to single out mine-prefixed branches is gone.
    """
    wt_by_name = {wt.workspace_name: wt for wt in ctx.wts}
    wt_by_path = {wt.path.resolve(): wt for wt in ctx.wts}
    pr_branches = {pr.branch for pr in ctx.prs}
    for ref in keep_refs:
        ws_name = ctx.names.get(ref, "")
        wt_opt = _resolve_wt(ref, ws_name, ctx.cwds, wt_by_path, wt_by_name)
        if (
            wt_opt is None
            or wt_opt.branch in pr_branches
            or wt_opt.branch in MAIN_BRANCHES
        ):
            continue
        wt = wt_opt
        _refresh_orphan(ctx, ref, wt, ws_name)


def _refresh_orphan(ctx: RepoCycle, ref: str, wt: Worktree, ws_name: str) -> None:
    """Apply the orphan/wip/stale pills to a worktree with no open PR.

    Display only — deliberately no nudge. A "still has no open PR, push or close
    it" message used to fire here every slow tick past a grace window, and it was
    the one automatic send not derived from an actionable defect: having no PR
    yet is the normal state of every branch between `cockpit new` and the first
    push, so it fired on healthy new work by construction. It also addressed the
    *session* rather than the user, asking an agent to choose between shipping
    half-finished work and deleting a worktree — a call only the user can make.
    The 🥚 pill says the same thing passively, and the row already shows it.
    **Do not** re-add it; its orphan_nudge_grace_hours config key went too.
    """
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
    changed = ctx.pill_state.get(ref) != orphan_snap
    if changed:
        print(
            f"  {verb('refreshed')} {cyan(ws_name)} → {ref}  [{yellow(tag)}]",
            flush=True,
        )
    if changed and not ctx.dry:
        ctx.pill_state[ref] = orphan_snap


_SPAWN_LOG = COCKPIT_HOME / "spawn.log"
# Suppress a re-spawn of the same branch for two slow ticks (default 300s each)
# so a manual SIGUSR1 kick can't double-launch while a `git fetch` +
# worktree add is still in flight. Expires so a failed creation is retried.
_SPAWN_INFLIGHT_TTL_SECONDS = 600
# Each relaunch that finds the worktree still missing doubles the wait, so a
# spawn that always fails stops relaunching every 10 minutes forever.
_SPAWN_BACKOFF_CAP_SECONDS = 6 * 3600


def _spawn_wait_seconds(launches: int) -> float:
    """600s after the first launch, doubling per relaunch, capped at 6h."""
    return min(
        _SPAWN_INFLIGHT_TTL_SECONDS * (1 << max(0, launches - 1)),
        _SPAWN_BACKOFF_CAP_SECONDS,
    )


def _bg_spawn_pr(
    ctx: RepoCycle, repo_name: str | None, number: int, branch: str, *, review: bool
) -> None:
    """Fire `cockpit new --pr <n> [--repo <name>] [--review --review-command …]`
    detached so the slow tick never blocks on `git fetch` + worktree add.

    Under `review=True` the per-repo `review_command` (e.g. `/pr-review`) rides
    along so the worktree's first turn runs that review; unset — the default —
    the flag is omitted and the child seeds cockpit's own review prose.

    Invoked via module dispatch (`python -m cockpit.cli new …`), NOT `spawn.py`
    by path: a path invocation puts the package dir on `sys.path[0]`, where
    `cockpit.py` shadows the `cockpit` package and the child dies on
    `ModuleNotFoundError: 'cockpit' is not a package` before doing anything.

    The child reuses the exact path `cockpit new` walks (create_worktree +
    spawn_pr_workspace), then the new worktree surfaces as cells on a later
    cycle — inventory is derived, not stored (see AGENTS.md). `--repo` is passed
    when the config entry has a name; otherwise the child's cwd-based discovery
    resolves the repo from `ctx.repo_path`. An in-flight guard keyed by branch
    in `pill_state` keeps back-to-back ticks from double-spawning; stderr/stdout
    land in `spawn.log` so detached failures are not silent.

    The child inherits the daemon's environment **minus every ticket-provider
    credential** (`config.credential_env_names` — the resolved names across all
    repos/orgs, plus the defaults). A spawned agent reads trackers through its
    MCP connectors, never the REST keys, and a `review_prs` session runs over a
    coworker's untrusted PR content; the daemon holds the credentials, the agent
    doesn't. Everything else passes through untouched (`PATH`, `COCKPIT_HOME`,
    `CMUX_*`) — the child is a full `cockpit new`.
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
        # Omitted when unset, rather than passed empty: the child's own default
        # is the same fallback, and an empty argv entry reads as a broken flag in
        # `spawn.log`.
        if command := review_command(ctx.cfg, ctx.repo_entry):
            cmd += ["--review-command", command]
    logfile: IO[bytes] | None = None
    try:
        # The detached child inherits this fd; the parent's own copy is closed in
        # the `finally` below, once Popen has handed it over.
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


# Seconds a worktree is left alone after it appears on disk before this cycle
# will attach a workspace to it. See `_too_young_to_adopt`.
_SPAWN_ADOPT_GRACE_SECONDS = 120.0


def _too_young_to_adopt(wt: Worktree, why: str) -> bool:
    """True when `wt` appeared on disk too recently for this cycle to spawn a
    workspace onto it — the process that created it is probably still finishing.

    `cockpit new` materialises the worktree BEFORE it creates the workspace, and
    the two are separate processes, so there is a window in which the worktree is
    real on disk while its workspace does not exist yet. A poll landing inside
    that window sees a worktree no workspace covers and spawns a second one: two
    cmux workspaces on one worktree, each starting its own Claude, each told to
    do the same task. Observed at ~2s; the fetch of `refs/pull/N/head` that
    precedes `git worktree add` can stretch it much further on a large repo,
    hence a grace generous beyond the measured window.

    A lock or a spawn-side registration would close the window rather than shrink
    it, but both mean cross-process state on disk — stored identity, which the
    inventory-is-derived rule exists to forbid — plus a stale-lock failure mode
    where a crashed `cockpit new` strands its worktree unadopted forever. Age is
    derived from the filesystem on every call and needs no cleanup.

    `worktree_age_seconds` returns `inf` for an unstattable path, so a transient
    filesystem error fails OPEN (spawn anyway), never silently withholding a
    workspace forever. **Do not** invert that.
    """
    age = worktree_age_seconds(wt.path)
    if age >= _SPAWN_ADOPT_GRACE_SECONDS:
        return False
    print(
        f"  {verb('skip')} "
        f"{dim(f'{why} {wt.short} — worktree is {age:.0f}s old, still settling')}",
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
    """Spawn/create the workspaces and worktrees a cycle is missing:

    1. PR-matched worktrees that lack a cmux workspace → spawn one.
    2. My open PRs with no local worktree → create worktree + workspace in the
       background (replaces the old "create one with cockpit new" warning).
    3. `review_prs`: every other-authored open PR without a worktree → create a
       review worktree (`spawn.py --review`) in the background. Uncapped, but
       gated to repo collaborators by default (see `review_external` below).
    4. My-prefix orphan worktrees not yet covered by any workspace → spawn one.

    Paths 1 and 4 — the two that attach a workspace to a worktree that already
    exists — are gated on `_too_young_to_adopt`, so a worktree `cockpit new` has
    just created isn't adopted out from under the process still spawning its
    workspace. Paths 2 and 3 have no worktree yet, so there is no age to read;
    their double-launch guard is `_bg_spawn_pr`'s in-flight key.

    A `use_worktree: false` repo (registered via bare `cockpit new`) opts out of
    all auto-spawning: its row still renders from `git worktree list` + the cell
    writers, but the user works in-place on the main worktree and never wants
    cockpit creating PR/orphan worktrees for it, so this returns early.
    """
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
        # Dependabot PRs are coworker-authored, so they'd flow through the
        # review-spawn path — but auto-creating a review worktree per dep bump is
        # noise. Opt in per-repo with `dependabot: true`; default is to skip them.
        allow_dependabot = bool(repo_entry.get("dependabot"))
        # External (non-collaborator) PRs carry untrusted body/diff content that
        # would reach a Bash-capable auto-spawned agent — a prompt-injection risk
        # on a public repo. Skip unless the author's `authorAssociation` is
        # OWNER/MEMBER/COLLABORATOR, or the repo opts in with `review_external`.
        allow_external = review_external(repo_entry)
        existing_branches = {w.branch for w in ctx.wts}
        for cand in ctx.review_candidates:
            if cand.author == ctx.self_user:
                continue  # mine — handled by skipped_self above
            if not allow_dependabot and is_dependabot(cand.author):
                continue  # dependabot PR, `dependabot` flag off — don't spawn
            if (
                not allow_external
                and cand.author_association not in COLLABORATOR_ASSOCIATIONS
            ):
                continue  # external contributor, `review_external` off — don't spawn
            if cand.branch in existing_branches:
                continue  # already have a worktree — tracked via the matched path
            _bg_spawn_pr(ctx, repo_name, cand.number, cand.branch, review=True)
    pr_branches = {pr.branch for pr in ctx.prs}
    my_prefix = f"{ctx.self_user}/"
    covered_paths = {p.resolve() for p in ctx.cwds.values()}
    # Live workspace names → the existing cwd(s) using each. A same-named
    # workspace rooted at a DIFFERENT, still-existing path is a cross-repo clash
    # (two repos each with a `foo` branch): spawning here would create a
    # duplicate-named workspace that churns every cycle, since cmux allows
    # duplicate names and the path-keyed dedup above never covers this path.
    # Dead-cwd workspaces are excluded — `close_gone_cwd_workspaces` reaps them,
    # so they must not suppress a legitimate spawn.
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
            # The prefix test above is a name the PR author chose; a fork head
            # named `<login>/x` is dropped from ctx.prs, so ask who owns it.
            review=head_is_foreign(wt.branch, ctx.repo_path, ctx.self_user),
            sidebar_color=repo_entry.get("sidebar_color"),
            seed=auto_prompt(ctx.cfg, repo_entry),
        )


def _resolve_skill_prompt(name: str, repo_path: Path) -> str | None:
    """Return the slash-command prompt for a skill, or None if not found.

    Lookup order mirrors `spawn.resolve_skill` (global always wins):
      1. ~/.claude/skills/<name>/skill.md
      2. <repo_path>/.claude/skills/<name>/skill.md

    `repo_path` is the managed repo running the skill — its `.claude/skills/`,
    NOT cockpit's own plugin tree (skills are configured per managed repo and
    run in that repo's worktree).
    """
    rel = Path(".claude") / "skills" / name / "skill.md"
    if (Path.home() / rel).exists():
        return f"/{name}"
    if (repo_path / rel).exists():
        return f"/{name}"
    return None


def _run_repo_skills(
    repo_entry: dict, *, dry: bool, strip_env: Iterable[str], deny: Iterable[str]
) -> None:
    """Run fast_skills (blocking, non-interactive) and slow_skills (workspace spawn)
    configured on the repo entry.

    fast_skills: `claude -p /<name>` in the repo's main worktree — completes inline.
    slow_skills: cmux new-workspace with `claude /<name>` — idempotent by workspace name.
    """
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
        # `command` is built by claude_command(), which shell_quote()s the prompt.
        # shell=True is required: `command` is a single string, not an argv list.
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
    """A fold-bound PR has a worktree but no live workspace yet.

    `_spawn_missing_workspaces` runs after this pass, so on the cycle that
    spawns a pile's workspaces (a daemon restart) the bucket reads empty and
    would dissolve a fold that is about to refill.
    """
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
    """Surviving workspace refs whose cwd sits inside this repo (its main
    worktree or any feature worktree). Scopes the global workspace list down
    to the repo being cycled — `ctx.cwds` spans every repo's workspaces.
    """
    roots = {ctx.repo_path.resolve()} | {wt.path.resolve() for wt in ctx.wts}
    owned: list[str] = []
    for ref in keep_refs:
        cwd = ctx.cwds.get(ref)
        if cwd is None:
            continue
        resolved = cwd.resolve()
        if any(parent in roots for parent in (resolved, *resolved.parents)):
            owned.append(ref)
    return owned


def _apply_repo_colors(ctx: RepoCycle, repo_entry: dict, keep_refs: set[str]) -> None:
    """Tint this repo's workspace sidebar entries with its `sidebar_color`.

    Optional per-repo `sidebar_color` (a cmux `WORKSPACE_COLORS` name); unset
    → no-op, so repos that don't set it keep cmux's default. Deduped via
    `pill_state` under a `color:<ref>` key so cmux is only touched when a
    workspace's color actually changes, and re-applied once after a daemon
    restart (when `pill_state` is empty). cmux-only — the wrapper no-ops on
    limux. A manual `clear-color` won't be re-tinted until the next restart.

    `sidebar_color` is validated at preflight (`_validate_sidebar_colors`), so
    a value reaching here is already a known cmux color.
    """
    color = repo_entry.get("sidebar_color")
    if not color or ctx.dry:
        return
    for ref in _repo_owned_refs(ctx, keep_refs):
        if ctx.pill_state.get(f"color:{ref}") == color:
            continue
        set_workspace_color(ref, color)
        ctx.pill_state[f"color:{ref}"] = color


def _stack_group_name(tip: Worktree, size: int) -> str:
    """Sidebar header for a stack: the tip PR's workspace label + its depth.

    Named for the *tip* — the deepest PR, the one the stack is currently about
    — matching the TUI, where the same tip heads the chain and everything it is
    stacked on lists flat beneath it.

    The header is a dedicated row (`create_workspace_group` keeps cmux's own
    spawned anchor), so `size` is exactly the number of member rows folded
    below it — the count and the fold agree.

    Carries the repo's `sidebar_tag` for the reason a member row does: a bare
    branch label says nothing about which repo the chain is in, and a stack is
    one repo, so the tag resolves exactly as it does for the rows below. Applied
    through `tag_workspace_name`, the one function that owns tag application,
    so the header and its members can't disagree about the separator.
    """
    return f"{tag_workspace_name(tip.label, tip.sidebar_tag)} ({size})"


def _review_bucket_key(repo_entry: dict) -> str:
    """Which review pile this repo's coworker PRs land in: its **org**, or its
    own name when it has none.

    An org is a team, and a team's PRs are one review queue however many repos
    they span — bucketing per repo instead scattered one queue across as many
    sidebar folds as the org has repos. Org-less repos keep a bucket of their
    own, which is exactly the old per-repo behaviour.
    """
    return str(repo_entry.get("org") or repo_entry.get("name") or "")


def _fold_tag(cfg: dict, repo_entry: dict) -> str:
    """The `sidebar_tag` naming a trailing fold's bucket, or `""` for none.

    Read off whatever the bucket *is* (`_review_bucket_key`): the org block for
    an org bucket, the repo entry for an org-less one. Deliberately **not** the
    repo's own merged tag on the org path — `apply_org_defaults` copies the org's
    scalar down and `expand_sidebar_tags` then rewrites `{repo}` per member, so
    a member reads `<glyph> mlops-os` and would label the whole org's fold with
    one repo's name.

    `{repo}` expands to nothing here for the same reason it expands to a name
    there: it is the per-repo half of the tag, and a fold spans repos. What
    survives is the constant the org declared, which is the glyph every member
    row is already showing. A tag that is *only* the token leaves nothing, and
    an empty result falls the header back to the bucket's own name.
    """
    org = repo_entry.get("org")
    block = (cfg.get("orgs") or {}).get(org) if org else repo_entry
    tag = (block or {}).get("sidebar_tag")
    if not isinstance(tag, str):
        return ""
    return tag.replace(REPO_TAG_TOKEN, "").strip()


def _review_group_name(key: str, size: int, tag: str = "") -> str:
    """Sidebar header for a coworker-review fold. Counted like a stack, since
    the anchor's row *is* the header and a bare label would read as a workspace.
    Identified by the bucket (org, or repo name) — several piles coexist, and
    `reviews (N)` twice over says nothing about whose reviews.

    A bucket with a `sidebar_tag` is named by it instead (`_fold_tag`): the
    glyph is the identity every member row below is already carrying, and it
    buys back the width an org name spends. The state word stays either way —
    an org's two folds are otherwise one small monochrome symbol apart, and an
    untagged `<name> (N)` is character-for-character a stack header.
    """
    return f"{tag or key} reviews ({size})"


def _snoozed_group_name(key: str, size: int, tag: str = "") -> str:
    """Sidebar header for a snoozed fold — PRs read and handed back (TUI `z`),
    waiting on someone else's comment or review. Keyed per repo, unlike
    reviews: one org-wide pile hid which repo a snooze belonged to. The org's
    glyph prefixes the repo name rather than replacing it, since every repo of
    an org shares that glyph. State and count lead, since the sidebar
    truncates the tail and a long repo name would hide them.
    """
    return f"{tag} 💤 ({size}) {key}" if tag else f"💤 ({size}) {key}"


@dataclass
class ReviewFolds:
    """Cross-repo accumulator for the two trailing sidebar folds.

    Reviews are keyed by org (`_review_bucket_key`), so they can't be
    reconciled inside the per-repo pass the way stacks are — a repo's own
    reviews are only part of its org's pile. Snoozed is keyed per repo
    (`snoozed_tags` names it) but shares the pass, so both trailing families
    are dissolved and re-parked together. `_reconcile_sidebar_groups` fills
    this as it walks each repo; `cycle_all` drains it once, after every repo.

    `reviews` is the coworker PRs I haven't read; `snoozed` is everything I have
    read and handed back (`NudgePref.snoozed`), mine or not — including a whole
    stacked chain whose tip is snoozed, contributed as one contiguous run. They
    are separate buckets rather than one, because they answer different
    questions — one is a queue to work through, the other a pile to ignore until
    someone replies.

    `owned` is the union of every repo's live workspace refs — the same
    spare-hand-added-workspaces guard the per-repo pass applies, which needs to
    tell "a member that stopped being a review" (ours, drop it) from "a foreign
    workspace the user added by hand" (leave it).

    `tags` is each bucket's `sidebar_tag` (`_fold_tag`), which names its folds in
    place of the bucket key. It rides here rather than being resolved in the
    cross-repo pass because that pass sees no config — the same reason `owned`
    travels — and it is bucket-determined, so every contributing repo writes the
    same value.

    `cwds` is cmux's ref → cwd map, so the cross-repo dissolve can tell
    cockpit's own anchors (`is_cockpit_anchor`) from a user's workspace.

    `partial` says a repo dropped out of the cycle before contributing, so an
    absent bucket means "not asked" rather than "empty" — see
    `_reconcile_review_groups`, which refuses to dissolve on that.
    """

    buckets: dict[str, list[str]] = field(default_factory=dict)
    snoozed: dict[str, list[str]] = field(default_factory=dict)
    tags: dict[str, str] = field(default_factory=dict)
    snoozed_tags: dict[str, str] = field(default_factory=dict)
    snoozed_buckets: dict[str, str] = field(default_factory=dict)
    owned: set[str] = field(default_factory=set)
    cwds: dict[str, Path] = field(default_factory=dict)
    partial: bool = False


def _reconcile_sidebar_groups(
    ctx: RepoCycle, keep_refs: set[str], folds: ReviewFolds | None = None
) -> None:
    """Fold this repo's workspaces into one cmux sidebar group per stacked-PR
    chain, and collect its coworker and snoozed PRs into `folds` for the two
    trailing piles.

    Stacks are derived, not stored (`lib.stacks.find_stacks` off `PR.base`), so
    this reconciles against cmux's live groups every slow tick rather than
    keeping a `pill_state` mirror: `workspace-group list` is the authority, and
    a group whose members left the stack (root merged, worktree torn down) is
    dissolved back into loose rows.

    Precedence on overlap, since a workspace can live in exactly one group:
    stacks, then snoozed, then reviews. A coworker PR inside a stack folds with
    its chain; a coworker PR I've already read sinks with `snoozed` rather than
    sitting in the to-read queue. Both trailing contributions are computed here,
    where `stacked` is known, but *folded* by `_reconcile_review_groups` at the
    end of the cycle, since those piles are keyed by org and span repos.

    A chain whose **tip** is snoozed is the one stack that doesn't get a group:
    its members go into the repo's `snoozed` pile whole, tip first, exactly where
    the TUI puts them (`worktree_table._split_snoozed` folds a snoozed chain
    into the repo's `▸ N snoozed` disclosure rather than beside it). The tip is
    the same discriminator `_row_band` uses, so a snooze below the tip still
    moves nothing. The chain only diverts when there is a pile to join: a
    repo-scoped kick passes no `folds` and runs no cross-repo pass, so it keeps
    its group and the next full cycle folds it.

    Only groups overlapping *this* repo's workspaces are touched — a group the
    user made by hand around unrelated workspaces is never claimed or dissolved.
    The one exception is a stack-iconed group left holding nothing but its own
    anchor: it overlaps no repo, so nobody would ever reclaim it, and it would
    strand as a duplicate sidebar header every time a stack's workspaces are
    closed and respawned. Review- and snooze-iconed groups are left alone
    entirely — they belong to the cross-repo pass, which sweeps its own strays
    (miss that filter and this pass dissolves a trailing fold every cycle, since
    it matches no `desired` stack). cmux-only and
    best-effort throughout (every verb is `check=False`); a missing backend just
    means no groups.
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
            continue  # a stack with fewer than two local workspaces isn't a fold
        # `find_stacks` walks root-first, so the last member is the tip: it
        # names the group and leads the fold (`create_workspace_group` lands
        # the first ref at the top), the same order the TUI renders.
        ordered = [tracked[pr.branch] for pr in (present[-1], *present[:-1])]
        refs = [ref for ref, _ in ordered]
        stacked.update(refs)
        # A snoozed tip hands the whole chain to the repo's snoozed pile instead
        # of keeping a group of its own: a workspace lives in exactly one group,
        # and the pile is where the TUI already files it. Only when a pile
        # exists to receive it — see the docstring.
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

        # Snoozed is resolved before reviews so a coworker PR I've already read
        # sinks with the snoozed pile rather than staying in the to-read queue —
        # a workspace can live in exactly one group. Passing `stacked` is what
        # keeps a snoozed *stack member* with its chain: pulling one member out
        # would split a fold that is still live. A chain whose *tip* is snoozed
        # is already in `snoozed_chains`, leading the pile as one contiguous
        # run — the same tip rule, and the same shape the TUI's `_split_snoozed`
        # renders.
        snoozed = snoozed_chains + _pile(
            lambda pr: bool((ctx.prefs.get(pr.number) or NudgePref()).snoozed),
            stacked,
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
    # A group headed by one of *this repo's* workspaces is swallowing that
    # member's row (see `create_workspace_group`) — a group cockpit built before
    # the anchor was split out, or a fold the user made by hand. Keep it in the
    # sweep but out of the match, so it dissolves and is rebuilt on a throwaway
    # anchor; every member is preserved either way.
    groups = [g for g in mine if g.anchor not in owned]
    # Cockpit's own anchor outlives its members: when a stack's last workspace
    # closes, the group is left holding nothing but its header, and `owned` can
    # never intersect it again — so a respawn builds a *second* group and the
    # old header strands in the sidebar forever. Swept by icon (only cockpit
    # sets one) and only when the group holds nothing but its own anchor.
    strays = [
        g
        for g in all_groups
        if g not in mine and g.icon == STACK_GROUP_ICON and set(g.members) <= {g.anchor}
    ]

    # Removals and dissolves run before any add or create, so an add never
    # meets a workspace still grouped elsewhere. Whether cmux would move or
    # refuse it then never matters, and `remove --workspace`, which names no
    # group, cannot pull a ref out of the group this pass just put it in.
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
        # A stack member still in another group leaves it first, a trailing
        # fold included: stacks win overlap.
        for ref in refs:
            if holder.get(ref) not in (None, group.ref if group else None):
                removals[ref] = None
        if group is None:
            continue
        for ref in group.members:
            # Only drop refs this repo owns — a hand-added foreign workspace in
            # the group is the user's business, not a stale stack member.
            if ref in owned and ref not in refs:
                removals[ref] = None
    for ref in removals:
        remove_from_workspace_group(ref)
    for group in mine + strays:
        if group.ref not in matched:
            ungroup_workspaces(group.ref)
            # Close only cockpit's own header; a hand-made group's anchor is
            # the user's workspace.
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


# The two trailing piles. Within an org, reviews sit above its repos' snoozed
# folds — the more passive pile under the queue (`_fold_order`).
_TRAILING_FOLDS: tuple[tuple[str, str, str, Callable[[str, int, str], str]], ...] = (
    ("buckets", "tags", REVIEW_GROUP_ICON, _review_group_name),
    ("snoozed", "snoozed_tags", SNOOZE_GROUP_ICON, _snoozed_group_name),
)

_TRAILING_ICONS = frozenset(icon for *_, icon, _ in _TRAILING_FOLDS)

_FOLD_RECORD_PREFIX = "fold:"


def _fold_record_key(icon: str, bucket: str) -> str:
    """`pill_state` key under which the slow pass records a trailing fold it
    left standing, so the fast tick can rebuild that exact fold if it vanishes.

    Keyed by icon + bucket because that pair is what identifies a pile across
    cycles; the group ref is not, since a rebuilt fold gets a new one.
    """
    return f"{_FOLD_RECORD_PREFIX}{icon}:{bucket}"


def restore_trailing_folds(pill_state: dict, *, dry: bool = False) -> None:
    """Rebuild a trailing fold that has vanished since the slow pass built it.

    The fast-tick half of `_reconcile_review_groups`, and deliberately the
    *narrowest* thing that closes the gap it exists for: a fold can be lost
    mid-interval (its anchor closed, cmux dropping a group that momentarily held
    nothing else), and the only thing that rebuilds one is the cross-repo pass at
    the end of a full `cycle_all` — so the sidebar reads flat, every review and
    snoozed row loose among the live ones, for up to a whole
    `slow_poll_interval_seconds`. Here it recovers in ~30s, the same self-heal
    cadence as the pidfile, the workspace name and the sidebar colour.

    **This is a replay, not a second authority, and that is the whole design.**
    Deriving fold membership here was the obvious shape and is the wrong one:
    the piles come from `PR.mine` / `NudgePref.snoozed` over the `gh` fetch, so a
    network-free derivation would have to read disk payloads, and absent payloads
    (fresh start, wiped cache) are indistinguishable from "this org has no
    reviews left" — the exact ambiguity `ReviewFolds.partial` exists to refuse to
    act on, with no analogue available here. So nothing is derived: the slow pass
    records the `(name, refs)` it left standing under `_fold_record_key`, and
    this replays that record verbatim.

    **It can only create.** No dissolve, no rename, no member add or remove, no
    re-park of a fold that is already there. Every failure mode therefore costs
    at most a missing fold for one more interval, never a closed one — the
    asymmetry that makes running this on a 30s network-free tick safe at all.

    The one move it makes is `lift_loose_workspaces`, which reorders rows and
    never touches a fold's membership, so a new workspace cmux appended below
    the folds rises within a fast tick instead of a slow one.

    Three guards, each covering a way "the fold is gone" can be wrong:

    * `read_workspace_groups` rather than `list_workspace_groups` — a failed read
      flattens to an empty list, which reads as "every fold is gone" and would
      duplicate every group still on screen. None means give up.
    * refs are filtered against live workspaces, so a fold whose members have
      since been closed is not rebuilt around dead refs. All gone → skip
      entirely, and leave the record for the slow pass to retire.
    * a live group of the same icon sharing any member means the fold is present
      (possibly re-membered since) — leave it alone. Matching by member overlap,
      never by name, for the same reason `_match_stack_group` does.

    The record lives in `pill_state`, the daemon's in-memory dict, **not** on
    disk: it is this process's memory of what it built, not stored inventory. A
    restart drops it, and the first slow cycle re-records — so a fresh daemon
    behaves exactly as it did before this existed.
    """
    if dry:
        return
    records = {k: v for k, v in pill_state.items() if k.startswith(_FOLD_RECORD_PREFIX)}
    if not records:
        return
    live = read_workspace_groups()
    if live is None:
        return  # cmux did not answer — "no folds" here would duplicate them all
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
    """Fold each org's coworker PRs into one trailing `<org> reviews (N)` group,
    and each repo's snoozed PRs into a `💤 (N) <repo>` group below it.

    The cross-repo half of `_reconcile_sidebar_groups`, run once at the end of
    `cycle_all` because the reviews pile is keyed by org: a repo alone can't tell
    whether its lone review has siblings in the org's other repos. Derived from
    `PR.mine` and `NudgePref.snoozed` every cycle, reconciled against cmux's live
    `workspace-group list` — never stored.

    Every review- or snooze-iconed group is cockpit's (nothing else sets those
    icons), so this pass owns the whole set: one that matches no bucket is
    dissolved, which also reaps a stranded anchor-only header for free. Each
    surviving fold is re-parked at the bottom of the sidebar — both are passive
    piles, out of the way of my own rows. A stacked chain whose tip is snoozed
    arrives here as ordinary members of the `snoozed` bucket (its stack group is
    dissolved upstream), so it folds away with the rest of the pile rather than
    keeping a row of its own — the shape the table already renders.

    The two families are matched separately (`_match_stack_group` keys on member
    overlap, which is icon-blind), so a fold can never be claimed by the wrong
    pile as a PR moves between them.

    **A single review folds too.** Unlike a stack (one PR is not a chain), a
    one-member reviews group is the point: it is the queue, and the queue reads
    the same at one item as at five. The dedicated anchor makes it possible —
    cmux only drops a group whose *anchor* is its last workspace. Same for a
    lone snooze.

    **Both piles are born collapsed** (`create_workspace_group(collapsed=True)`),
    the same statement the `--to-index 9999` sink makes in the other dimension:
    not my turn. cmux creates every group expanded, so without it a fold pops
    open on the tick that builds it. Create-time only — a per-cycle re-assert
    would shut a fold the user had just expanded to read, and unlike the sink
    there is nothing to self-heal (an expand is a gesture, not drift). A stack
    is the live queue, so `_reconcile_sidebar_groups` keeps its default.

    **`folds.partial` suspends the dissolve, and that guard is the difference
    between a cosmetic miss and a destructive one.** Every other pass here is
    additive or idempotent; dissolving is the one irreversible thing the cycle
    does to the sidebar, because it closes the fold's anchor workspace. The
    buckets are built from `ctx.tracked`, which is built from the `gh` fetch, so
    a repo that never reached `_reconcile_sidebar_groups` (a transient
    `list_relevant_prs` failure, an unreachable path, a raising cycle) leaves
    its org's bucket **absent** — indistinguishable from "this org has no
    reviews any more". Dissolving on that reads a network blip as a decision:
    an hour of GitHub SSH refusals had the daemon tear down all four folds and
    close their anchors on every bad cycle, then rebuild them from scratch on
    every good one, reshuffling the sidebar each time and burning ~180 groups in
    a session. So an incomplete cycle keeps every fold it can't vouch for and
    lets the next healthy cycle reap. **Do not** make this conditional on the
    bucket being empty rather than on the cycle being complete — an empty
    bucket is exactly the ambiguous case. A stranded anchor-only header waits a
    cycle; that is cosmetic, and cheap next to closing a live fold.

    **Each standing fold is recorded in `pill_state` for the fast tick to
    replay** (`_fold_record_key` → `restore_trailing_folds`). This pass is the
    only thing that can build a trailing fold, and it runs once at the end of a
    full cycle, so a fold lost mid-interval leaves the sidebar flat for up to
    `slow_poll_interval_seconds`. The record is what lets the 30s tick put it
    back without deriving anything of its own. Retiring a record rides the
    `partial` guard for the same reason the dissolve does — see there.
    """
    if dry:
        return
    live = list_workspace_groups()
    # Both families share one read, so their removals and dissolves all run
    # before any add or create, for the reason `_reconcile_sidebar_groups` gives.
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
            # What this pass decided the fold should be, so the fast tick can
            # replay it if the group is lost mid-interval — see
            # `restore_trailing_folds`. Written for a fold that ends the pass
            # standing, whether it was created here or matched in place.
            if pill_state is not None:
                record_key = _fold_record_key(icon, key)
                recorded.add(record_key)
                pill_state[record_key] = {"name": name, "refs": list(refs)}
            # An anchor that is one of the pile's own workspaces is swallowing
            # that member's row, so keep it out of the match: the group
            # dissolves below and is rebuilt on a throwaway anchor, members
            # preserved either way.
            group = _match_stack_group(
                [g for g in groups if g.anchor not in folds.owned], refs, matched
            )
            if group is not None:
                matched.add(group.ref)
            plan.append(
                (_fold_order(folds, attr, family, key), name, refs, icon, group)
            )
        if folds.partial:
            continue  # an absent bucket is "not asked", not "empty" — see above
        # Retiring a record is a dissolve by another name — it stops the fast
        # tick rebuilding a pile this cycle decided is gone — so it rides the
        # same `partial` guard, above. Otherwise an incomplete cycle would drop
        # the record for a fold it deliberately declined to dissolve, and the
        # next lost anchor would go unrepaired for a full interval.
        if pill_state is not None:
            for stale in [
                k
                for k in pill_state
                if k.startswith(f"{_FOLD_RECORD_PREFIX}{icon}:") and k not in recorded
            ]:
                del pill_state[stale]
        dissolve.extend(g for g in groups if g.ref not in matched)

    # A ref another group holds is pulled out before the add below, which a
    # cmux that refuses an already-grouped workspace would otherwise drop.
    holder = {ref: g.ref for g in live for ref in g.members if ref != g.anchor}
    removals: dict[str, None] = {}
    for *_, refs, _icon, group in plan:
        for ref in refs:
            if ref in holder and (group is None or holder[ref] != group.ref):
                removals[ref] = None
        if group is None:
            continue
        for ref in group.members:
            # Only drop refs cockpit owns — a hand-added foreign workspace in
            # the group is the user's business, not a stale review.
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
    # Each `--to-index 9999` lands below everything moved before it, so moving
    # in sorted order lays the folds out in that order.
    for _order, ref in sorted(standing):
        move_workspace_group_to_end(ref)
    if standing:
        lift_loose_workspaces(_TRAILING_ICONS)


def _fold_order(
    folds: ReviewFolds, attr: str, family: int, key: str
) -> tuple[str, int, str]:
    """Sidebar sort key for a trailing fold: its org bucket, then family
    (reviews before snoozed), then its own key — so an org's snoozed folds sit
    directly under that org's reviews fold.
    """
    bucket = folds.snoozed_buckets.get(key, key) if attr == "snoozed" else key
    return (bucket, family, key)


def _match_stack_group(
    groups: list[WorkspaceGroup], refs: list[str], matched: set[str]
) -> WorkspaceGroup | None:
    """The existing group that already holds this stack, if any.

    Matched by membership rather than name: names are cosmetic (and collide
    across repos), while a workspace ref identifies exactly one row. The root's
    group wins; otherwise any group sharing a member, so a stack that grew or
    lost its root is updated in place instead of duplicated.
    """
    for candidate in (
        (g for g in groups if refs[0] in g.members),
        (g for g in groups if set(refs) & set(g.members)),
    ):
        group = next((g for g in candidate if g.ref not in matched), None)
        if group is not None:
            return group
    return None


def _reconcile_worktree_lifecycle(ctx: RepoCycle, *, dry: bool) -> None:
    """Backend-agnostic worktree teardown: reap merged-clean worktrees + stale
    local branch refs. Runs on every backend — git + a best-effort workspace
    close (`check=False`: real on cmux/limux, no-op on 'none'); its lone pill
    side effect (`apply_devdone_pill`) no-ops on limux.
    """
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
    """Ids named in this cycle's PR delivery footers, from the `ticket` blocks
    `_write_pr_caches` just resolved — fresher than `ctx.pr_payloads`, whose
    pre-write snapshot lags a cycle."""
    return [
        str(ticket.get("id") or "")
        for block in ctx.linear_blocks.values()
        for ticket in (block or {}).get("tickets") or []
    ]


def _collect_ticket_inbox(ctx: RepoCycle, repo_entry: dict, inbox: TicketInbox) -> None:
    """Record this repo's contribution to the ticket inbox — no network.

    The fetch itself is the cross-repo `publish` pass's, because a repo alone
    can't tell whether its tracker credential is shared with a sibling. All this
    does is name the bucket, the credential and the scope, exactly as
    `_reconcile_sidebar_groups` only *collects* into `ReviewFolds`.
    """
    provider = provider_for(ctx.cfg, repo_entry)
    if provider is None:
        return  # `tickets: none` — the repo tracks nothing to put in an inbox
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
        # Skipped before it could contribute — a missing path, an unresolvable
        # nwo, cmux down, or (the common one) a transient `list_relevant_prs`
        # failure. Its org's fold buckets stay absent, which the cross-repo pass
        # must not read as "no reviews left"; see `ReviewFolds.partial`.
        if folds is not None:
            folds.partial = True
        if inbox is not None:
            inbox.partial = True
        if spawn_failures is not None:
            spawn_failures.partial = True
        return
    _write_pr_caches(ctx)
    # Reached only after a successful fetch: `_prepare_cycle` returns None on a
    # failed one, so an absent PR here means closed, never "couldn't ask".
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
    # After `_write_pr_caches`, which is what resolves the `ticket` blocks the
    # in-flight half reads.
    if inbox is not None:
        _collect_ticket_inbox(ctx, repo_entry, inbox)

    # Per-step backend gating in one fixed order (identical to pre-limux cmux
    # behaviour; non-cmux backends just skip tiers they can't run). Three tiers —
    # full rationale in docs/state-machine.md:
    #   • cmux-only (`not ctx.headless`): pills / colors / dedup (cmux PID refs).
    #   • workspace-capable (`workspaces_ready`): spawn / skills (cmux + limux).
    #   • backend-agnostic (unconditional): Linear / autoclose / reap / ff.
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


def _drain_close_requests(dry: bool) -> None:
    """Process pending close markers (enqueued by the TUI's `c`/`C` actions and
    autoclose) through the shared teardown.

    Refused markers (a dirty tree reappeared between probe and drain; a
    non-forced marker also re-checks unlanded commits and an open PR) are dropped
    with a log line — the user re-presses `C` in the TUI to force-retry. Each
    verdict is recorded for a waiting `cockpit close`; expired markers are logged.
    """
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
        label = req.name or req.ref
        print(
            f"  {verb('refused', color=yellow)} {label}: " + "; ".join(blockers),
            file=sys.stderr,
            flush=True,
        )
        if not dry:
            daemon_signal.pop(path)


def _reap_workspace_orphans(repos: list[dict], self_user: str, *, dry: bool) -> None:
    """Close cockpit-owned workspaces whose worktree no longer exists.

    Ownership is derived from cwd: a workspace is cockpit's iff its cwd
    resolves under a registered repo's path or one of its live worktrees.
    Workspaces outside every registered repo are ignored entirely.

    Within owned workspaces, a stranded one (no matching live worktree by
    cwd or name) is enqueued for tear-down — but only when Claude is idle.
    If Claude is mid-turn the reap is deferred to the next cycle so we
    don't yank the session out from under an active turn. Every owned orphan
    is reaped; the mine-prefix check only gates whether the stale local branch
    ref is also deleted — a coworker-spawned branch ref is left in place.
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
            # Identity only (path/branch) — skip the dirty/unlanded stat forks.
            # `sidebar_tag` matters here: the reap keys on `workspace_name`
            # (`wt_by_name` below), so an untagged listing would fail to match a
            # tagged live workspace and read it as an orphan.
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
        """`<login>/` for the repo's own host — the login is per host."""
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
        wt_opt = _resolve_wt(ref, ws_name, cwds, wt_by_path, wt_by_name)
        if wt_opt is not None:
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
        last_known_branch = (
            ws_name if ws_name.startswith(_my_prefix(repo_path)) else None
        )
        req = TeardownRequest(
            ref=ref,
            name=ws_name,
            worktree_path=None,
            branch=last_known_branch,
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
    """Names the slow tick's current step to `on_progress` and prints how long
    the previous one took, so a long tick shows where its time goes."""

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
    """Reconcile every managed repo, serially.

    `cycle_repo` writes each repo's cache cells to disk before the next repo is
    fetched, so a renderer reading those cells can surface a finished repo while
    later repos are still doing `gh` round-trips. `on_repo_done`, if given, is
    invoked after each repo (success or caught error) to let the caller republish
    the table incrementally instead of waiting for the whole tick. It is a pure
    read-side hook — it must never write a cache cell (only the daemon does).

    `only_repo` (a repo path) scopes the cycle to the single matching repo — the
    TUI passes it so a row keypress (mute/close/spawn/open) refreshes just that
    row's repo without round-tripping `gh` for every other repo. A scoped run
    still drains the close queue (a `c`/`C` teardown lands there) but skips the
    repo-spanning sweeps (`close_gone_cwd_workspaces`, `_reconcile_review_groups`,
    `_reap_workspace_orphans`) — those are global housekeeping the next full
    periodic tick handles, not work the keypress is waiting on.

    `on_progress` receives the name of each step as it starts (`3/7 <repo>`,
    then the cross-repo passes). Like `on_repo_done` it is display-only."""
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
            return  # unknown repo path — nothing scoped to reconcile
    else:
        # A repo the user parked in the TUI (`h`) is dormant, not just hidden: no
        # `gh` fetch, no cells, no auto-spawn, no nudges, no ticket writes. Only
        # the periodic/full cycle honours this — an explicit `only_repo` is a
        # deliberate gesture at that one repo (`cockpit close` from inside a
        # parked worktree), and the close-queue drain below runs either way.
        hidden = load_hidden()
        repos = [
            e
            for e in repos
            if str(Path(os.path.expanduser(e["path"])).resolve()) not in hidden
        ]
    # Worktree teardown drains on every backend — the TUI `c`/`C` close path
    # (which enqueues here) was dead on limux/none until now.
    _drain_close_requests(dry=dry)
    if only_repo is None and has_workspace_backend():
        try:
            close_gone_cwd_workspaces(dry=dry)
        except CmuxUnavailable as e:
            ts = datetime.now().isoformat(timespec="seconds")
            print(
                f"[{ts}] {yellow('skip')} close_gone_cwd_workspaces: cmux unavailable: {e}",
                file=sys.stderr,
                flush=True,
            )
    # The reviews pile is keyed by org, so it can only be folded once every repo
    # has contributed. Scoped runs skip the fold along with the other sweeps.
    folds = ReviewFolds() if only_repo is None else None
    # The ticket inbox is keyed by org too, and its fetch groups by credential
    # across repos — so like the fold it can only be drained after every repo has
    # reported, and a scoped run skips it.
    inbox = TicketInbox() if only_repo is None else None
    # Failed background spawns: same shape, same scoping.
    spawn_failures = SpawnFailures() if only_repo is None else None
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
                full_cycle=only_repo is None,
            )
        except Exception as e:
            # Any exception, not just I/O: a repo's PR text is author-controlled,
            # and one parser raising on it must not stop every other repo.
            # The repo may have raised before folding, so its buckets can't be
            # trusted to mean "empty". Over-conservative when it raised *after*
            # contributing — that costs one deferred reap, never a closed fold.
            if folds is not None:
                folds.partial = True
            if inbox is not None:
                inbox.partial = True
            if spawn_failures is not None:
                spawn_failures.partial = True
            ts = datetime.now().isoformat(timespec="seconds")
            print(
                f"[{ts}] cycle error for {repo_entry.get('name')}: {e}\n"
                f"{traceback.format_exc()}",
                file=sys.stderr,
                flush=True,
            )
        # Surface this repo's freshly-written cells before fetching the next one.
        # A failing callback must not abort the remaining repos.
        if on_repo_done is not None:
            try:
                on_repo_done()
            # Deliberately broad — a render hiccup can't stop the tick.
            except Exception as e:
                ts = datetime.now().isoformat(timespec="seconds")
                print(
                    f"[{ts}] {yellow('skip')} on_repo_done for "
                    f"{repo_entry.get('name')}: {e}",
                    file=sys.stderr,
                    flush=True,
                )
    if inbox is not None:
        step("ticket inbox")
        # Network, but bounded: one round-trip per (provider, credential, org),
        # not per repo. Its own failures are already isolated per bucket — this
        # guard is for an unexpected raise, which must not cost the sweeps below.
        try:
            publish_ticket_inbox(inbox, cfg, dry=dry)
        except (RuntimeError, subprocess.SubprocessError, OSError) as e:
            ts = datetime.now().isoformat(timespec="seconds")
            print(
                f"[{ts}] {yellow('skip')} ticket inbox: {e}",
                file=sys.stderr,
                flush=True,
            )
    if spawn_failures is not None:
        try:
            publish_spawn_failures(spawn_failures, dry=dry)
        except OSError as e:
            ts = datetime.now().isoformat(timespec="seconds")
            print(
                f"[{ts}] {yellow('skip')} spawn failures: {e}",
                file=sys.stderr,
                flush=True,
            )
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
            ts = datetime.now().isoformat(timespec="seconds")
            print(f"[{ts}] {yellow('skip')} brief: {e}", file=sys.stderr, flush=True)
    if folds is not None and not _cache_only(cfg):
        step("sidebar folds")
        try:
            _reconcile_review_groups(folds, dry=dry, pill_state=pill_state)
        except CmuxUnavailable as e:
            ts = datetime.now().isoformat(timespec="seconds")
            print(
                f"[{ts}] {yellow('skip')} _reconcile_review_groups: cmux unavailable: {e}",
                file=sys.stderr,
                flush=True,
            )
    # Orphan-workspace reap stays cmux-only: its idle-safety gate
    # (`workspace_is_idle`) reads the `idle=` pill that only cmux's Stop hook
    # writes, so on limux it is always absent and the reaper would defer every
    # orphan forever. `close_gone_cwd_workspaces` (cwd-existence, no idle gate)
    # is the limux-safe workspace reaper; this one needs the idle signal.
    if only_repo is None and not _cache_only(cfg):
        step("orphan reap")
        try:
            _reap_workspace_orphans(repos, self_user, dry=dry)
        except CmuxUnavailable as e:
            ts = datetime.now().isoformat(timespec="seconds")
            print(
                f"[{ts}] {yellow('skip')} _reap_workspace_orphans: cmux unavailable: {e}",
                file=sys.stderr,
                flush=True,
            )
    step.done()
