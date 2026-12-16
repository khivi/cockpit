from __future__ import annotations

from pathlib import Path

import pytest
from textual.app import App

from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import (
    HEADER_KEY_PREFIX,
    HIDDEN_ROW_KEY,
    WorktreeTable,
)

pytestmark = pytest.mark.asyncio


class HostApp(App):
    def compose(self):
        yield WorktreeTable(show_tickets=False)


def make_wt(root: Path, name: str, branch: str) -> Worktree:
    return Worktree(path=root / name, branch=branch)


async def test_inventory_rows_and_arrow_keys(tmp_path):
    wts = [make_wt(tmp_path, n, f"me/feat-{n}") for n in "abc"]
    app = HostApp()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("repo", "repo", None, "none", wts)])
        await pilot.pause()
        assert table.row_count == 4
        table.focus()
        table.move_cursor(row=0)
        await pilot.pause()
        assert table.current_path() is None
        assert table.current_repo_name() == "repo"
        await pilot.press("down")
        await pilot.pause()
        assert table.cursor_row == 1
        assert table.current_path() == str(wts[0].path)
        assert table.current_repo_name() == "repo"


async def test_disclosure_row_only_when_repos_parked(tmp_path):
    wt = make_wt(tmp_path, "a", "me/feat")
    inv = [("alpha", "alpha", None, "none", [wt])]
    app = HostApp()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory(inv)
        await pilot.pause()
        assert table.row_count == 2
        assert not table.move_cursor_to_key(HIDDEN_ROW_KEY)
        table.update_inventory(inv, None, {"beta"})
        await pilot.pause()
        assert table.row_count == 3
        assert table.move_cursor_to_key(HIDDEN_ROW_KEY)
        assert table.move_cursor_to_key(f"{HEADER_KEY_PREFIX}alpha")
        assert table.cursor_row == 0
        table.update_inventory(inv, None, {"beta"}, True)
        await pilot.pause()
        assert table.row_count == 4


async def test_empty_inventory(tmp_path):
    app = HostApp()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([])
        await pilot.pause()
        assert table.row_count == 0
        assert table.current_path() is None
        assert table.current_repo_name() is None


async def test_no_disclosure_row_when_nothing_parked_footer_offers_hide(tmp_path):
    from cockpit.tui.app import CockpitApp
    from cockpit.tui.widgets.footer_bar import FooterBar

    wt = make_wt(tmp_path, "a", "me/feat")
    app = CockpitApp(
        slow_tick=lambda on_repo_done=None, only_repo=None, on_progress=None: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=True,
    )
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one(WorktreeTable)
        table.update_inventory([("alpha", "alpha", None, "none", [wt])])
        await pilot.pause()
        assert table.row_count == 2
        assert not table.move_cursor_to_key(HIDDEN_ROW_KEY)
        table.move_cursor(row=0)
        await pilot.pause()
        assert "Hide" in app.query_one(FooterBar).global_text
