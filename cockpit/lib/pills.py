from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .gh import PR
    from .git import Worktree
    from .nudges import NudgePref


def ci_glyph(ci: str) -> str:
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
    state = (pr.state or "OPEN").lower()
    return "draft" if pr.is_draft and state == "open" else state


def decide_pills(
    pr: PR, wt: Worktree | None, pref: NudgePref | None = None
) -> list[dict]:
    pills: list[dict] = []
    if pref is not None and pref.muted:
        pills.append({"kind": "muted"})
    if wt is not None and wt.locked:
        pills.append({"kind": "locked"})
    if wt is not None and wt.rebasing:
        pills.append({"kind": "rebase"})
    if wt is not None and wt.merging:
        pills.append({"kind": "merge"})
    # The dirty count only restates an in-flight rebase/merge, so it is skipped then.
    if wt is not None and wt.dirty_count > 0 and not (wt.rebasing or wt.merging):
        pills.append({"kind": "wip", "count": wt.dirty_count})
    if pr.ci.startswith("failed"):
        pills.append(
            {
                "kind": "ci_failed",
                "phase": pr.ci.split(":", 1)[1] if ":" in pr.ci else "",
            }
        )
    elif pr.ci in ("pending", "passed", "unknown"):
        pills.append({"kind": f"ci_{pr.ci}"})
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
            {"kind": "pr", "number": pr.number, "status": pr_status(pr), "ci": pr.ci}
        )
    return pills
