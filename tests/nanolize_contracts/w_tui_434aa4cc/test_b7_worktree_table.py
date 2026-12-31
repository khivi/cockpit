from __future__ import annotations

from pathlib import Path

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.content import Content
from textual.coordinate import Coordinate

import cockpit.lib.cache as cache_mod
from cockpit.lib.cache import find_pr_payload
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import (
    FOLD_CAP,
    ICON_PR_MUTED,
    ICON_PR_NUDGE,
    ROW_INDENT,
    SNOOZED_CAP,
    WorktreeTable,
    column_labels,
    row_capabilities,
    row_tooltips,
    snoozed_row_key,
    worktree_cells,
)

SLOT = 3


@pytest.fixture
def seed(tmp_path):
    """Write flat cache cells for worktrees under tmp_path; remove them after."""
    made: list[Path] = []

    def put(name, wt, value):
        p = cache_mod.cwd_cache(name, wt.path)
        p.write_text(value)
        made.append(p)

    yield put
    for p in made:
        p.unlink(missing_ok=True)


def mkwt(tmp_path, path="feat", branch="khivi/feat-x", **kw):
    return Worktree(path=tmp_path / path, branch=branch, **kw)


def wslabel(label, *, depth=0, glyph=""):
    slot = glyph + " " * (SLOT - cell_len(glyph))
    return f"{ROW_INDENT}{'  └ ' if depth else ''}{slot}{label}"


class Host(App[None]):
    def compose(self) -> ComposeResult:
        yield WorktreeTable(id="table")


def first(wt, **kw):
    return worktree_cells(
        wt,
        None,
        "none",
        payload=find_pr_payload(wt.branch, "r"),
        show_tickets=False,
        **kw,
    )[0].plain


def test_stacked_row_is_indented(tmp_path, seed):
    root = mkwt(tmp_path, "root", "khivi/a")
    child = mkwt(tmp_path, "child", "khivi/b")
    seed("pr-base", child, root.branch)
    assert first(root, depth=1) == wslabel("khivi-a", depth=1)


def test_unstacked_row_has_no_indent(tmp_path):
    wt = mkwt(tmp_path, "solo", "khivi/solo")
    assert first(wt) == wslabel("khivi-solo")


def test_indent_precedes_the_nudge_glyph(tmp_path, seed):
    wt = mkwt(tmp_path, "bell", "khivi/b")
    seed("pr-nudge", wt, "ci")
    assert first(wt, depth=1) == wslabel("khivi-b", depth=1, glyph=ICON_PR_NUDGE)


def test_snoozed_row_carries_no_glyph(tmp_path, seed):
    wt = mkwt(tmp_path, "dozing", "khivi/dozing", branch_prefix="khivi/")
    seed("pr-snoozed", wt, "snoozed")
    assert first(wt) == wslabel("dozing")


def test_snoozed_row_shows_no_bell_and_tooltip(tmp_path, seed):
    wt = mkwt(tmp_path, "resting", "khivi/resting", branch_prefix="khivi/")
    seed("pr-snoozed", wt, "snoozed")
    seed("pr-nudge", wt, "ci")
    assert first(wt) == wslabel("resting")
    tips = row_tooltips(
        wt, "none", payload=find_pr_payload(wt.branch, "r"), show_tickets=False
    )
    assert tips[0] == "Snoozed until a new comment or review"


def test_snoozed_row_still_shows_its_mute(tmp_path, seed):
    wt = mkwt(tmp_path, "both", "khivi/both", branch_prefix="khivi/")
    seed("pr-snoozed", wt, "snoozed")
    seed("pr-muted", wt, "muted")
    assert first(wt) == wslabel("both", glyph=ICON_PR_MUTED)


def test_every_glyph_takes_the_same_slot(tmp_path, seed):
    starts = set()
    for cell_name, value in (("pr-muted", "muted"), ("pr-nudge", "ci"), ("", "")):
        wt = mkwt(tmp_path, cell_name or "quiet", f"khivi/{cell_name}")
        if cell_name:
            seed(cell_name, wt, value)
        plain = first(wt)
        starts.add(cell_len(plain[: plain.index("khivi")]))
    assert starts == {len(ROW_INDENT) + SLOT}


def test_row_capabilities_snoozed(tmp_path, seed):
    wt = mkwt(tmp_path, "nap", "khivi/napping")
    seed("pr-num", wt, "9")
    seed("pr-snoozed", wt, "snoozed")
    assert row_capabilities(
        wt, "none", payload=find_pr_payload(wt.branch, "r")
    ) == frozenset({"pr", "snoozed"})


def test_row_tooltips_blank_when_no_data(tmp_path):
    tips = row_tooltips(
        mkwt(tmp_path),
        "none",
        payload=None,
        show_tickets=False,
    )
    assert len(tips) == 10 and all(t is None for t in tips)


@pytest.mark.parametrize(
    ("raw", "glyph", "tip"),
    [
        ("question", "❓", "Waiting on your answer to a question"),
        ("plan", "📋", "Waiting on plan approval"),
        ("permission", "✋", "Waiting on a permission prompt"),
        ("", "", None),
        ("bogus", "", None),
    ],
)
def test_wait_column_shows_what_the_dialog_waits_on(tmp_path, raw, glyph, tip):
    wt = mkwt(tmp_path)
    cache_mod.write_session_wait_cache(wt.path, raw)
    col = column_labels(show_tickets=False).index("✋")
    try:
        cells = worktree_cells(
            wt,
            None,
            "none",
            payload=find_pr_payload(wt.branch, "r"),
            show_tickets=False,
        )
        assert cells[col].plain == glyph
        assert (
            row_tooltips(
                wt, "none", payload=find_pr_payload(wt.branch, "r"), show_tickets=False
            )[col]
            == tip
        )
    finally:
        cache_mod.cwd_cache("session-wait", wt.path).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_snoozed_rows_collapse_then_expand(tmp_path, seed):
    dozing = mkwt(tmp_path, "dozing", "khivi/dozing")
    mine = mkwt(tmp_path, "mine", "khivi/mine")
    seed("pr-snoozed", dozing, "snoozed")
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [dozing, mine])])
        await pilot.pause()
        assert table.row_count == 3
        assert table.get_row_at(1)[0].plain == wslabel("khivi-mine")
        fold = table.get_row_at(2)
        assert fold[0].plain == f"{ROW_INDENT}▸ 1 snoozed"
        assert "khivi-dozing" in fold[-1].plain
        table.update_inventory(
            [("R", "R", None, "none", [dozing, mine])], expanded_snoozed={"R"}
        )
        await pilot.pause()
        assert table.row_count == 4
        assert table.get_row_at(2)[0].plain == f"{ROW_INDENT}▾ 1 snoozed"
        assert table.get_row_at(3)[0].plain == wslabel("khivi-dozing")
        assert table.move_cursor_to_key(snoozed_row_key("R"))
        caps = table.current_capabilities()
        assert caps is not None
        assert SNOOZED_CAP in caps and FOLD_CAP in caps and "expanded" in caps


@pytest.mark.asyncio
async def test_update_inventory_renders_stack_tip_first(tmp_path, seed):
    root = mkwt(tmp_path, "stack-root", "khivi/root")
    child = mkwt(tmp_path, "stack-child", "khivi/child")
    seed("pr-base", child, root.branch)
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [root, child])])
        await pilot.pause()
        assert table.get_row_at(1)[0].plain == wslabel("khivi-child")
        assert table.get_row_at(2)[0].plain == wslabel("khivi-root", depth=1)


@pytest.mark.asyncio
async def test_hover_sets_value_tooltips(tmp_path, seed):
    wt = mkwt(tmp_path, "hovertips", "khivi/hover")
    seed("pr-state", wt, "APPROVED")
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [wt])])
        await pilot.pause()
        col = column_labels(show_tickets=False).index("🔀")
        table.watch_hover_coordinate(Coordinate(0, 0), Coordinate(1, col))
        assert isinstance(table.tooltip, Content)
        assert table.tooltip.plain == "Approved"
