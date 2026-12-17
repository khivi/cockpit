from __future__ import annotations

from pathlib import Path

import pytest

from cockpit.lib.cmux import (
    Answer,
    answers_by_cwd,
    find_cockpit_workspaces,
    parse_ports,
    rest_pending,
)
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree


def make_pr(**overrides) -> PR:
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


def make_wt(path: Path, branch: str) -> Worktree:
    return Worktree(path=path, branch=branch, branch_prefix="khivi/")


def test_non_normalized_cwd_matches(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    wt = make_wt(real_dir, "khivi/feature-z")
    pr = make_pr(number=1, branch="khivi/feature-z")
    ref = "workspace:4"
    result = find_cockpit_workspaces(
        [pr], [wt], names={}, cwds={ref: tmp_path / "sub" / ".." / "real"}
    )
    assert result == {ref: (pr, wt)}


def test_ref_matching_no_worktree_skipped(tmp_path):
    wt = make_wt(tmp_path / "dir-a", "khivi/feature-a")
    wt.path.mkdir()
    pr = make_pr(branch="khivi/feature-a")
    assert (
        find_cockpit_workspaces(
            [pr], [wt], names={}, cwds={"workspace:5": tmp_path / "unrelated"}
        )
        == {}
    )


def test_worktree_without_pr_skipped(tmp_path):
    wt = make_wt(tmp_path / "dir-a", "khivi/no-pr-branch")
    wt.path.mkdir()
    other = make_pr(branch="khivi/some-other-branch")
    assert (
        find_cockpit_workspaces([other], [wt], names={}, cwds={"workspace:6": wt.path})
        == {}
    )


def test_union_of_cwd_and_name_refs(tmp_path):
    a = make_wt(tmp_path / "dir-a", "khivi/feature-a")
    b = make_wt(tmp_path / "dir-b", "khivi/feature-b")
    a.path.mkdir()
    b.path.mkdir()
    pr_a = make_pr(number=1, branch="khivi/feature-a")
    pr_b = make_pr(number=2, branch="khivi/feature-b")
    result = find_cockpit_workspaces(
        [pr_a, pr_b],
        [a, b],
        names={"workspace:name-only": b.workspace_name},
        cwds={"workspace:cwd-only": a.path},
    )
    assert result == {"workspace:cwd-only": (pr_a, a), "workspace:name-only": (pr_b, b)}


def test_duplicate_branch_last_pr_wins(tmp_path):
    wt = make_wt(tmp_path / "dir-a", "khivi/feature-a")
    wt.path.mkdir()
    first = make_pr(number=1, branch="khivi/feature-a")
    second = make_pr(number=2, branch="khivi/feature-a")
    ref = "workspace:1"
    result = find_cockpit_workspaces(
        [first, second], [wt], names={}, cwds={ref: wt.path}
    )
    assert result == {ref: (second, wt)}


@pytest.mark.parametrize(
    ("reason", "pending"),
    [
        (None, False),
        ("mid-turn", True),
        ("not at rest (Needs input)", True),
        ("not at rest (no Claude session)", True),
        ("parked", False),
        ("muted or snoozed", False),
    ],
)
def test_rest_pending(reason, pending):
    assert rest_pending(reason) is pending


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ([], []),
        ([3000, 3001], [3000, 3001]),
        ([{"port": 5173, "pid": 1}, "3000", 3000], [3000, 5173]),
        (["x", None, True, 0, 70000, {"nope": 1}], []),
        (None, []),
    ],
)
def test_parse_ports(raw, want):
    assert parse_ports(raw) == want


def test_answers_by_cwd_keeps_newest_completed(monkeypatch):
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "SELF")
    workspaces = [
        {"id": "W1", "current_directory": "/r/feat"},
        {"id": "W2", "current_directory": "/r/feat"},
        {"id": "W3", "current_directory": "/r/other"},
        {"id": "SELF", "current_directory": "/r/cockpit"},
    ]

    def n(ws, sub, body, ts, read):
        return {
            "workspace_id": ws,
            "subtitle": sub,
            "body": body,
            "created_at": ts,
            "is_read": read,
        }

    notifications = [
        n("W1", "Completed in feat", "old", "2026-11-29T10:00:00Z", True),
        n("W2", "Completed in feat", "new", "2026-11-29T11:00:00Z", False),
        n("W1", "Waiting", "ping", "2026-11-29T12:00:00Z", False),
        n("W3", "Waiting", "ping", "2026-11-29T12:00:00Z", False),
        n("SELF", "Completed in cockpit", "x", "2026-11-29T12:00:00Z", False),
        n("GONE", "Completed in gone", "y", "2026-11-29T12:00:00Z", False),
    ]
    assert answers_by_cwd(notifications, workspaces) == {
        Path("/r/feat"): Answer("new", "2026-11-29T11:00:00Z", False)
    }
