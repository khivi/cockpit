from __future__ import annotations

import pytest
from textual.app import App
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static

from cockpit.lib import cache
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.header_bar import OFF, RUNNING, WAITING, status_text
from cockpit.tui.widgets.tickets_screen import TicketsScreen
from cockpit.tui.widgets.worktree_table import (
    ROW_INDENT,
    column_labels,
    worktree_cells,
)

WAIT, DIRTY, DIFFC, APPROVAL, STATUS = "✋", "✎", "📝", "🔀", "📍"


def test_status_text_slow_countdown_sentinels():
    assert status_text(WAITING, OFF).endswith("waiting")
    assert "off" not in status_text(WAITING, OFF)
    assert status_text(OFF, OFF).endswith("off")
    assert status_text(RUNNING, OFF).endswith("running…")
    assert status_text(0, OFF).endswith("0:00")
    assert status_text(65, OFF).endswith("1:05")
    assert status_text(300, OFF).endswith("5:00")


def test_status_text_fast_sentinels():
    assert status_text(65, WAITING).endswith("waiting")
    assert status_text(65, RUNNING).endswith("running…")
    assert status_text(65, 20).endswith("0:20")


def test_column_labels_layout():
    assert column_labels(show_tickets=False) == (
        "Workspace", WAIT, "PR", DIRTY, DIFFC, APPROVAL, "CI", "💬", "Author", "Title",
    )
    assert column_labels(show_tickets=True) == (
        "Workspace", WAIT, "PR", DIRTY, DIFFC, APPROVAL, "CI", "💬",
        "Ticket", STATUS, "Author", "Title",
    )


def mk_wt(tmp_path, name, branch="khivi/feat-x", **kw):
    return Worktree(path=tmp_path / name, branch=branch, **kw)


def plain_cells(wt, show_tickets=False):
    return [c.plain for c in worktree_cells(wt, "r", None, "none", show_tickets=show_tickets)]


def test_cell_count_matches_columns(tmp_path):
    wt = mk_wt(tmp_path, "cc")
    assert len(plain_cells(wt)) == len(column_labels(show_tickets=False)) == 10
    assert len(plain_cells(wt, show_tickets=True)) == len(column_labels(show_tickets=True)) == 12


def test_workspace_label_strips_prefix(tmp_path):
    wt = mk_wt(tmp_path, "w1", branch="khivi/my-feature", branch_prefix="khivi/")
    assert plain_cells(wt)[0] == ROW_INDENT + " " * 3 + "my-feature"


def test_workspace_tinted_by_repo_color(tmp_path):
    wt = mk_wt(tmp_path, "w2", branch="khivi/c", branch_prefix="khivi/")
    colored = worktree_cells(wt, "r", "Blue", "none", show_tickets=False)[0]
    plain = worktree_cells(wt, "r", None, "none", show_tickets=False)[0]
    assert colored.plain == plain.plain == ROW_INDENT + " " * 3 + "c"
    assert colored.spans
    assert [str(sp.style) for sp in plain.spans] == ["bold"]


def test_pr_columns_with_state_icon(tmp_path):
    wt = mk_wt(tmp_path, "pr1")
    cache.cwd_cache("pr-num", wt.path).write_text("123")
    cache.cwd_cache("pr-state", wt.path).write_text("APPROVED")
    cache.cwd_cache("pr-checks", wt.path).write_text("✓")
    cache.cwd_cache("pr-comments", wt.path).write_text("2")
    cache.cwd_cache("pr-title", wt.path).write_text("Add the thing")
    cells = plain_cells(wt)
    labels = column_labels(show_tickets=False)
    assert cells[labels.index("PR")] == "#123"
    assert cells[labels.index("Author")] == ""
    assert cells[labels.index(APPROVAL)] == "✅"
    assert cells[labels.index("CI")] == "✓"
    assert cells[labels.index("💬")] == "2"
    assert cells[labels.index(DIRTY)] == ""
    assert cells[labels.index("Title")] == "Add the thing"


@pytest.mark.parametrize(
    "raw,icon",
    [("DRAFT", "📝"), ("REVIEW_REQUIRED", "👀"), ("CHANGES_REQUESTED", "🔴"), ("MERGED", "🟣")],
)
def test_approval_state_icons(tmp_path, raw, icon):
    wt = mk_wt(tmp_path, raw.lower())
    cache.cwd_cache("pr-state", wt.path).write_text(raw)
    assert plain_cells(wt)[column_labels(show_tickets=False).index(APPROVAL)] == icon


def test_changes_requested_colored_red(tmp_path):
    wt = mk_wt(tmp_path, "cr")
    cache.cwd_cache("pr-state", wt.path).write_text("CHANGES_REQUESTED")
    cell = worktree_cells(wt, "r", None, "none", show_tickets=False)[
        column_labels(show_tickets=False).index(APPROVAL)
    ]
    assert cell.plain == "🔴"
    assert "red" in str(cell.style)


class HostApp(App[None]):
    def compose(self):
        yield Static("host")


@pytest.mark.asyncio
async def test_a_marker_never_widens_the_ticket_column():
    app = HostApp()
    long_id = "PLAT-" + "9" * 40
    ticket = {
        "id": long_id, "team": "PLAT", "title": "t", "state": "Todo",
        "url": f"https://linear.app/acme/issue/{long_id}",
        "updated_at": "2026-09-09T10:00:00Z",
    }
    async with app.run_test() as pilot:
        await app.push_screen(
            TicketsScreen({"platform": [ticket]}, {long_id: ["infra", "cluster"]})
        )
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        cell = str(table.get_cell_at(Coordinate(1, 0)))
        assert 5 < len(cell) <= 27
