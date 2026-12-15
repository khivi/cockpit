"""Semantic pill decisions derived from PR + Worktree state.

Both the cmux side panel and the Claude Code statusLine footer render the same
set of pills; this module is the single decider. Each surface owns a
`kind -> styled-pill` map and applies its own emoji/color/ANSI choices.

`decide_pills(pr, wt)` returns an ordered list of `{"kind": str, **payload}`
dicts. Surfaces consume the list in order; emission order is the canonical
display order.

The `state` kind (MERGED/CLOSED) is emitted always; surfaces decide whether to
render it. cmux drops it (via a `None` renderer in cmux._CMUX_RENDERERS) because
the `pr` kind below already carries the state. Footer keeps it because the
statusLine renders in any git dir indefinitely, including
merged-but-not-cleaned-up worktrees (e.g. dirty worktrees autoclose skips).

The four `ci_*` kinds are the same story: cmux drops them because the `pr` kind
carries `ci` in its payload and renders it as a trailing glyph, so a card would
otherwise spend two of its few lines on one PR. The footer has a whole line per
pill and keeps them.

The `pr` kind is the one pill that names the PR itself (number + state), and it
exists because cmux's *native* sidebar PR row resolves a branch to the wrong PR
when that branch has carried more than one: a second PR on a reused branch
renders as the first, closed one. That row is not settable from cockpit (it is
cmux's own GitHub integration — no `pr` key in `list-status`, no field on
`workspace.list`), so the only fix is to turn it off (`cockpit setup` sets
`sidebar.showPullRequests: false` via `cmux_config.py`) and render our own from `ctx.prs`, which
is `is:open`-scoped and so cannot pick a stale PR. Draftness rides here too —
which is why cmux drops the separate `draft` pill, and why turning
`showPullRequests` back on double-renders both PR number and draft state.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .gh import PR
    from .git import Worktree
    from .nudges import NudgePref


def ci_glyph(ci: str) -> str:
    """One-char glyph for a PR's CI state. Empty when state is missing."""
    if ci.startswith("failed"):
        return "✗"
    return {"passed": "✓", "pending": "•", "unknown": "?"}.get(ci, "")


KIND_ORDER = (
    "muted",
    "locked",
    "rebase",
    "merge",
    "wip",
    "ci_failed",
    "ci_pending",
    "ci_passed",
    "ci_unknown",
    "unaddressed",
    "changes_requested",
    "conflict",
    "draft",
    "approved",
    "state",
    "pr",
)


def pr_status(pr: PR) -> str:
    """`draft` / `open` / `merged` / `closed` for the `pr` pill's label.

    Draftness only supersedes OPEN: a closed draft is more usefully described as
    closed, and MERGED is unreachable for a draft.
    """
    state = (pr.state or "OPEN").lower()
    return "draft" if pr.is_draft and state == "open" else state


def _muted_pill(pref: NudgePref | None) -> dict | None:
    if pref is None or not pref.muted:
        return None
    return {"kind": "muted"}


def decide_pills(
    pr: PR,
    wt: Worktree | None,
    pref: NudgePref | None = None,
) -> list[dict]:
    """Ordered semantic pill list for `pr` (and its local `wt` if known).

    Each entry has `kind` plus optional payload (e.g. `count`, `phase`,
    `state`). Order is canonical — see KIND_ORDER. No styling, no emoji.

    `pref` is the persisted nudge pref (mute state). When the PR is muted, a
    `muted` pill anchors the front of the list.
    """
    pills: list[dict] = []
    muted = _muted_pill(pref)
    if muted is not None:
        pills.append(muted)
    if wt is not None and wt.locked:
        pills.append({"kind": "locked"})
    if wt is not None and wt.rebasing:
        pills.append({"kind": "rebase"})
    if wt is not None and wt.merging:
        pills.append({"kind": "merge"})
    # A rebase or merge in flight is exactly what made the tree dirty, so the
    # count restates the pill above it — and a cmux card has only three rows
    # before "Show more", which the two together were spending on one event.
    if wt is not None and wt.dirty_count > 0 and not (wt.rebasing or wt.merging):
        pills.append({"kind": "wip", "count": wt.dirty_count})
    if pr.ci.startswith("failed"):
        phase = pr.ci.split(":", 1)[1] if ":" in pr.ci else ""
        pills.append({"kind": "ci_failed", "phase": phase})
    elif pr.ci == "pending":
        pills.append({"kind": "ci_pending"})
    elif pr.ci == "passed":
        pills.append({"kind": "ci_passed"})
    elif pr.ci == "unknown":
        pills.append({"kind": "ci_unknown"})
    if pr.unaddressed > 0:
        pills.append({"kind": "unaddressed", "count": pr.unaddressed})
    elif pr.review_decision == "CHANGES_REQUESTED":
        pills.append({"kind": "changes_requested"})
    if pr.mergeable == "CONFLICTING":
        pills.append({"kind": "conflict"})
    if pr.is_draft:
        pills.append({"kind": "draft"})
    if pr.review_decision == "APPROVED":
        pills.append({"kind": "approved"})
    if pr.state and pr.state != "OPEN":
        pills.append({"kind": "state", "state": pr.state})
    if pr.number:
        pills.append(
            {
                "kind": "pr",
                "number": pr.number,
                "status": pr_status(pr),
                "ci": pr.ci,
            }
        )
    return pills
