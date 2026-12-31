from __future__ import annotations

import pytest
from textual.app import App, ComposeResult

import cockpit.lib.cache as cache_mod
from cockpit.lib.cache import find_pr_payload
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import (
    WorktreeTable,
    column_labels,
    row_tooltips,
    worktree_cells,
)


class Host(App[None]):
    def compose(self) -> ComposeResult:
        yield WorktreeTable(id="table")


@pytest.fixture
def seed():
    made = []

    def put(name, wt, value):
        p = cache_mod.cwd_cache(name, wt.path)
        p.write_text(value)
        made.append(p)

    yield put
    for p in made:
        p.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_one_branch_in_three_repos_snoozes_one_row(tmp_path, seed):
    a, b, c = (
        Worktree(
            path=tmp_path / p, branch="khivi/ci-gatekeeper", branch_prefix="khivi/"
        )
        for p in ("repo-a/gate", "repo-b/gate", "repo-c/gate")
    )
    seed("pr-num", a, "82")
    seed("pr-snoozed", a, "snoozed")
    seed("pr-num", b, "20")
    seed("pr-num", c, "27")
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory(
            [
                ("A", "A", None, "none", [a]),
                ("B", "B", None, "none", [b]),
                ("C", "C", None, "none", [c]),
            ]
        )
        await pilot.pause()
        assert table.snoozed_paths("A") == [str(a.path)]
        assert table.snoozed_paths("B") == []
        assert table.snoozed_paths("C") == []
    pr = column_labels(show_tickets=False).index("PR")
    assert (
        worktree_cells(
            b, None, "none", payload=find_pr_payload(b.branch, "B"), show_tickets=False
        )[pr].plain
        == "#20"
    )
    assert (
        worktree_cells(
            c, None, "none", payload=find_pr_payload(c.branch, "C"), show_tickets=False
        )[pr].plain
        == "#27"
    )


@pytest.mark.parametrize(
    ("wait", "state", "glyph", "tip"),
    [
        ("", "unread 2000-01-01T00:00:00Z", "●", "New answer ("),
        ("", "read 2000-01-01T00:00:00Z", "○", "Last answer ("),
        ("question", "unread 2000-01-01T00:00:00Z", "❓", "Waiting on your answer"),
        ("", "", "", None),
    ],
)
def test_wait_column_shows_the_latest_answer_when_nothing_waits(
    tmp_path, seed, wait, state, glyph, tip
):
    wt = Worktree(path=tmp_path / "feat", branch="khivi/feat-x")
    cache_mod.write_session_wait_cache(wt.path, wait)
    cache_mod.write_session_answer_cache(wt.path, "Merged #31." if state else "", state)
    seed("session-wait", wt, wait)
    seed("session-answer", wt, "Merged #31." if state else "")
    col = 1  # the wait column follows Workspace
    assert column_labels(show_tickets=False)[0] == "Workspace"
    cells = worktree_cells(
        wt, None, "none", payload=find_pr_payload(wt.branch, "r"), show_tickets=False
    )
    assert cells[col].plain == glyph
    got = row_tooltips(
        wt, "none", payload=find_pr_payload(wt.branch, "r"), show_tickets=False
    )[col]
    if tip is None:
        assert got is None
    else:
        assert got is not None
        assert got.startswith(tip)
        assert got.endswith("Merged #31.") or wait
