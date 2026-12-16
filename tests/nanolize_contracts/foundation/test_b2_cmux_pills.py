"""Migrated status_pills tests (pure mapping of PR + worktree to cmux pills)."""

from __future__ import annotations

from pathlib import Path

from cockpit.lib.cmux import ACTIONABLE_KEYS, status_pills
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree


def mk_pr(**overrides) -> PR:
    base: dict = {
        "number": 1,
        "title": "t",
        "branch": "khivi/feature",
        "url": "https://example/pr/1",
        "author": "khivi",
        "is_draft": False,
        "review_decision": "REVIEW_REQUIRED",
        "mergeable": "MERGEABLE",
        "ci": "passed",
        "unaddressed": 0,
        "total_from_others": 0,
        "state": "OPEN",
        "updated_at": "",
    }
    base.update(overrides)
    return PR(**base)


def mk_wt(dirty: int = 0) -> Worktree:
    return Worktree(path=Path("/tmp/wt"), branch="khivi/feature", dirty_count=dirty)


OPEN_PR_PILL = ("pr", "🟢 PR #1 open ✓", "#16a34a")


def test_status_pills_matches_decisions():
    out = status_pills(mk_pr(ci="failed:lint", unaddressed=2), mk_wt(dirty=1))
    assert out == [
        ("wip", "✏️ 1 dirty", "#ff9500"),
        ("comments", "💬 2 unaddressed", "#eb445a"),
        ("pr", "🟢 PR #1 open ✗", "#eb445a"),
    ]


def test_drops_state_pill():
    assert status_pills(mk_pr(state="MERGED"), mk_wt()) == [
        ("pr", "🟣 PR #1 merged ✓", "#8957e5")
    ]


def test_conflict_emits_merge_key():
    assert status_pills(mk_pr(mergeable="CONFLICTING"), mk_wt()) == [
        ("merge", "⚠️ conflict", "#ff9500"),
        OPEN_PR_PILL,
    ]


def test_ci_unknown_reddens_the_pr_pill():
    assert status_pills(mk_pr(ci="unknown"), mk_wt()) == [
        ("pr", "🟢 PR #1 open ?", "#eb445a")
    ]


def test_pr_pill_icon_and_color_track_state():
    assert status_pills(mk_pr(number=332), mk_wt())[-1] == (
        "pr", "🟢 PR #332 open ✓", "#16a34a")
    assert status_pills(mk_pr(number=332, is_draft=True), mk_wt())[-1] == (
        "pr", "⚪ PR #332 draft ✓", "#6b7280")
    assert status_pills(mk_pr(number=330, state="MERGED"), mk_wt())[-1] == (
        "pr", "🟣 PR #330 merged ✓", "#8957e5")
    assert status_pills(mk_pr(number=296, state="CLOSED"), mk_wt())[-1] == (
        "pr", "🔴 PR #296 closed ✓", "#eb445a")


def test_drops_ci_pills_because_the_pr_pill_carries_ci():
    for ci in ("passed", "failed:lint", "pending", "unknown"):
        out = status_pills(mk_pr(ci=ci), mk_wt())
        assert out
        assert all(k != "ci" for k, _, _ in out), ci


def test_pr_pill_glyph_and_color_track_ci():
    for ci, glyph, color in (
        ("passed", "✓", "#16a34a"),
        ("failed:lint", "✗", "#eb445a"),
        ("failed", "✗", "#eb445a"),
        ("pending", "•", "#ff9500"),
        ("unknown", "?", "#eb445a"),
    ):
        assert status_pills(mk_pr(ci=ci), mk_wt())[-1] == (
            "pr", f"🟢 PR #1 open {glyph}", color), ci


def test_failing_ci_outranks_the_pr_state_color():
    assert status_pills(mk_pr(is_draft=True, ci="failed:1"), mk_wt())[-1] == (
        "pr", "⚪ PR #1 draft ✗", "#eb445a")


def test_passing_ci_leaves_the_state_color_alone():
    assert status_pills(mk_pr(state="MERGED"), mk_wt())[-1][2] == "#8957e5"


def test_pr_pill_has_no_trailing_space_without_ci():
    assert status_pills(mk_pr(ci="none"), mk_wt())[-1] == (
        "pr", "🟢 PR #1 open", "#16a34a")


def test_ci_stays_in_actionable_keys():
    assert "ci" in ACTIONABLE_KEYS


def test_drops_draft_pill_because_the_pr_pill_says_draft():
    out = status_pills(mk_pr(is_draft=True), mk_wt())
    assert all(k != "draft" for k, _, _ in out)
    assert out[-1] == ("pr", "⚪ PR #1 draft ✓", "#6b7280")


def test_owner_pill_added_for_coworker():
    out = status_pills(mk_pr(author="bob"), mk_wt(), self_user="khivi")
    assert out[0] == ("owner", "👥 @bob", "#3b82f6")


def test_owner_pill_absent_for_self():
    out = status_pills(mk_pr(author="khivi"), mk_wt(), self_user="khivi")
    assert out and all(k != "owner" for k, _, _ in out)


def test_owner_pill_absent_when_self_user_none():
    out = status_pills(mk_pr(author="bob"), mk_wt())
    assert out and all(k != "owner" for k, _, _ in out)
