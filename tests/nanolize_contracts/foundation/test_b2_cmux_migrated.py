from pathlib import Path

from cockpit.lib.cmux import (
    ACTIONABLE_KEYS,
    DEVDONE_KEY,
    MUTED_KEY,
    WORKSPACE_COLORS,
    YELLOW,
    status_pills,
)
from cockpit.lib.colors import CMUX_COLOR_ANSI
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree
from cockpit.lib.nudges import NudgePref

OPEN_PR_PILL = ("pr", "🟢 PR #1 open ✓", "#16a34a")


def make_pr(**overrides) -> PR:
    base = {
        "number": 1, "title": "t", "branch": "khivi/feature",
        "url": "https://example/pr/1", "author": "khivi", "is_draft": False,
        "review_decision": "REVIEW_REQUIRED", "mergeable": "MERGEABLE",
        "ci": "passed", "unaddressed": 0, "total_from_others": 0,
        "state": "OPEN", "updated_at": "",
    }
    base.update(overrides)
    return PR(**base)


def make_wt() -> Worktree:
    return Worktree(path=Path("/tmp/wt"), branch="khivi/feature",
                    rebasing=False, merging=False, dirty_count=0)


def test_devdone_not_in_actionable_keys():
    assert DEVDONE_KEY not in ACTIONABLE_KEYS


def test_status_pills_mute_emits_muted_tuple_at_front():
    out = status_pills(make_pr(), make_wt(), pref=NudgePref(muted=True))
    assert out[0] == (MUTED_KEY, "🔇 muted", YELLOW)
    assert out[-1] == OPEN_PR_PILL


def test_status_pills_no_mute_no_muted_tuple():
    out = status_pills(make_pr(), make_wt(), pref=NudgePref())
    assert out
    assert all(k != MUTED_KEY for k, _, _ in out)


def test_status_pills_muted_with_owner_pill_for_coworker():
    out = status_pills(make_pr(author="bob"), make_wt(), self_user="khivi",
                       pref=NudgePref(muted=True))
    assert out[0] == ("owner", "👥 @bob", "#3b82f6")
    assert (MUTED_KEY, "🔇 muted", YELLOW) in out


def test_workspace_colors_include_cockpit_defaults():
    assert {"Blue", "Teal", "Purple"} <= WORKSPACE_COLORS


def test_workspace_colors_derived_from_color_ansi_map():
    assert frozenset(CMUX_COLOR_ANSI) == WORKSPACE_COLORS
