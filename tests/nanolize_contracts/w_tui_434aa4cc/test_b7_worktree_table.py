from __future__ import annotations

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult

import cockpit.lib.cache as cache_mod
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import (
    ICON_PR_MUTED,
    ICON_PR_NUDGE,
    ROW_INDENT,
    WorktreeTable,
    column_labels,
    row_capabilities,
    row_tooltips,
    snoozed_row_key,
    worktree_cells,
)

SLOT = 3
WAIT = "✋"
APPROVAL = "🔀"


@pytest.fixture(autouse=True)
def flat_dir():
    cache_mod.FLAT_CACHE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)


@pytest.fixture
def root(tmp_path):
    return tmp_path


def mkwt(root, path="feat", branch="khivi/feat-x", **kw):
    return Worktree(path=root / path, branch=branch, **kw)


def seed(stem, wt, value):
    cache_mod.atomic_write(cache_mod.cwd_cache(stem, wt.path), value)


def plain(wt, **kw):
    return [c.plain for c in worktree_cells(wt, "repo", None, "none", show_tickets=False, **kw)]


def colidx(label):
    return column_labels(show_tickets=False).index(label)


def wslabel(label, *, depth=0, glyph=""):
    slot = glyph + " " * (SLOT - cell_len(glyph))
    return f"{ROW_INDENT}{'  └ ' if depth else ''}{slot}{label}"


class Host(App[None]):
    def compose(self) -> ComposeResult:
        yield WorktreeTable(id="table")


def test_row_tooltips_blank_when_no_data(root):
    tips = row_tooltips(mkwt(root), "r", "none", show_tickets=False)
    assert len(tips) == 10 and all(t is None for t in tips)


def test_approval_tooltip_decodes_value(root):
    wt = mkwt(root, "hover", "khivi/hover")
    seed("pr-state", wt, "APPROVED")
    tips = row_tooltips(wt, "r", "none", show_tickets=False)
    assert tips[colidx(APPROVAL)] == "Approved"


def test_stacked_row_is_indented_under_the_chain_tip(root):
    r = mkwt(root, "root", "khivi/a")
    assert plain(r, depth=1)[0] == wslabel("khivi-a", depth=1)


def test_unstacked_row_has_no_indent(root):
    wt = mkwt(root, "solo", "khivi/solo")
    assert plain(wt)[0] == wslabel("khivi-solo")


@pytest.mark.asyncio
async def test_update_inventory_renders_a_stack_tip_first(root):
    a = mkwt(root, "stack-root", "khivi/root")
    b = mkwt(root, "stack-child", "khivi/child")
    seed("pr-base", b, a.branch)
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [a, b])])
        await pilot.pause()
        assert table.get_row_at(1)[0].plain == wslabel("khivi-child")
        assert table.get_row_at(2)[0].plain == wslabel("khivi-root", depth=1)


@pytest.mark.asyncio
async def test_a_deep_stack_is_flat_under_the_tip_via_table(root):
    a = mkwt(root, "a", "khivi/a")
    b = mkwt(root, "b", "khivi/b")
    c = mkwt(root, "c", "khivi/c")
    seed("pr-base", b, a.branch)
    seed("pr-base", c, b.branch)
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [a, b, c])])
        await pilot.pause()
        assert table.get_row_at(1)[0].plain == wslabel("khivi-c")
        assert table.get_row_at(2)[0].plain == wslabel("khivi-a", depth=1)
        assert table.get_row_at(3)[0].plain == wslabel("khivi-b", depth=1)


@pytest.mark.asyncio
async def test_snoozed_rows_collapse_behind_a_disclosure_row(root):
    dozing = mkwt(root, "dozing", "khivi/dozing")
    mine = mkwt(root, "mine", "khivi/mine")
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


@pytest.mark.asyncio
async def test_no_fold_row_when_nothing_snoozed(root):
    mine = mkwt(root, "mine", "khivi/mine")
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [mine])])
        await pilot.pause()
        assert table.row_count == 2
        assert table.move_cursor_to_key(snoozed_row_key("R")) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("show_cost", [False, True])
async def test_disclosure_tail_lands_in_title_not_cost(root, show_cost):
    dozing = mkwt(root, "dozing", "khivi/dozing")
    seed("pr-snoozed", dozing, "snoozed")

    class H(App[None]):
        def compose(self) -> ComposeResult:
            yield WorktreeTable(show_cost=show_cost, id="table")

    app = H()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [dozing])])
        await pilot.pause()
        cols = column_labels(show_tickets=False, show_cost=show_cost)
        fold = table.get_row_at(table.row_count - 1)
        by = dict(zip(cols, (c.plain for c in fold), strict=False))
        assert "khivi-dozing" in by["Title"]
        assert by.get("$", "") == ""


def test_indent_precedes_the_nudge_glyph(root):
    wt = mkwt(root, "bell", "khivi/b")
    seed("pr-nudge", wt, "ci")
    assert plain(wt, depth=1)[0] == wslabel("khivi-b", glyph=ICON_PR_NUDGE, depth=1)


def test_snoozed_row_carries_no_glyph(root):
    wt = mkwt(root, "dz", "khivi/dozing", branch_prefix="khivi/")
    seed("pr-snoozed", wt, "snoozed")
    assert plain(wt)[0] == wslabel("dozing")


def test_snoozed_row_shows_no_bell(root):
    wt = mkwt(root, "rest", "khivi/resting", branch_prefix="khivi/")
    seed("pr-snoozed", wt, "snoozed")
    seed("pr-nudge", wt, "ci")
    assert plain(wt)[0] == wslabel("resting")
    tips = row_tooltips(wt, "r", "none", show_tickets=False)
    assert tips[0] == "Snoozed until a new comment or review"


def test_snoozed_row_still_shows_its_mute(root):
    wt = mkwt(root, "both", "khivi/both", branch_prefix="khivi/")
    seed("pr-snoozed", wt, "snoozed")
    seed("pr-muted", wt, "muted")
    assert plain(wt)[0] == wslabel("both", glyph=ICON_PR_MUTED)


@pytest.mark.asyncio
async def test_one_branch_in_three_repos_snoozes_one_row(root):
    a, b, c = (
        mkwt(root, p, "khivi/ci-gatekeeper", branch_prefix="khivi/")
        for p in ("repo-a/gate", "repo-b/gate", "repo-c/gate")
    )
    seed("pr-num", a, "82")
    seed("pr-snoozed", a, "snoozed")
    seed("pr-num", b, "20")
    seed("pr-num", c, "27")
    assert plain(b)[colidx("PR")] == "#20"
    assert plain(c)[colidx("PR")] == "#27"
    app = Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [a, b, c])])
        await pilot.pause()
        assert table.row_count == 4
        assert table.get_row_at(3)[0].plain == f"{ROW_INDENT}▸ 1 snoozed"
        assert [table.get_row_at(i)[colidx("PR")].plain for i in (1, 2)] == ["#20", "#27"]


def test_every_glyph_takes_the_same_slot_so_labels_align(root):
    starts = set()
    for name, value in (("pr-muted", "muted"), ("pr-nudge", "ci"), ("", "")):
        wt = mkwt(root, name or "quiet", f"khivi/{name}")
        if name:
            seed(name, wt, value)
        text = plain(wt)[0]
        starts.add(cell_len(text[: text.index("khivi")]))
    assert starts == {len(ROW_INDENT) + SLOT}


def test_row_capabilities_snoozed(root):
    wt = mkwt(root, "feat", "khivi/napping")
    seed("pr-num", wt, "9")
    seed("pr-snoozed", wt, "snoozed")
    assert row_capabilities(wt, "r", "none") == frozenset({"pr", "snoozed"})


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
def test_wait_column_shows_what_the_dialog_waits_on(root, raw, glyph, tip):
    wt = mkwt(root)
    cache_mod.write_session_wait_cache(wt.path, raw)
    assert plain(wt)[colidx(WAIT)] == glyph
    assert row_tooltips(wt, "r", "none", show_tickets=False)[colidx(WAIT)] == tip


@pytest.mark.parametrize(
    ("wait", "state", "glyph", "tip"),
    [
        ("", "unread 2000-01-01T00:00:00Z", "●", "New answer ("),
        ("", "read 2000-01-01T00:00:00Z", "○", "Last answer ("),
        ("question", "unread 2000-01-01T00:00:00Z", "❓", "Waiting on your answer"),
        ("", "", "", None),
    ],
)
def test_wait_column_shows_latest_answer_when_nothing_waits(root, wait, glyph, state, tip):
    wt = mkwt(root)
    cache_mod.write_session_wait_cache(wt.path, wait)
    cache_mod.write_session_answer_cache(wt.path, "Merged #31." if state else "", state)
    assert plain(wt)[colidx(WAIT)] == glyph
    got = row_tooltips(wt, "r", "none", show_tickets=False)[colidx(WAIT)]
    if tip is None:
        assert got is None
    else:
        assert got.startswith(tip)
        assert got.endswith("Merged #31.") or wait
