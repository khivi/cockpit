r"""Headless tests for the ticket-inbox overlay (cockpit/tui/widgets/tickets_screen.py).

The screen is handed already-filtered payloads and posts a `Start` carrying a
spawn source — a string `cockpit new` routes — without closing, since the inbox
is a list you work down. These pin that contract plus the properties that are
load-bearing rather than cosmetic: the URL-over-id source rule (the only form
that routes a GitHub issue or a Trello card), the org-qualified row key (one
ticket can legitimately sit under two orgs), and the `strip_control` pass over
tracker text (a title is written by whoever filed the ticket).

The app-side wiring — the `i` key, the `in_flight` filter, the unroutable refusal
— is in test_app.py.
"""

from __future__ import annotations

import pytest
from textual.app import App, ComposeResult
from textual.coordinate import Coordinate
from textual.widgets import DataTable, Static

from cockpit.tui.widgets.tickets_screen import (
    _TICKET_MAX,
    AMBIGUOUS_MARK,
    STARTED_STATE,
    UNROUTABLE_MARK,
    TicketsScreen,
    ticket_source,
)


class _Host(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self.started: list[str] = []

    def compose(self) -> ComposeResult:
        yield Static("host", id="host")

    def on_tickets_screen_start(self, event: TicketsScreen.Start) -> None:
        self.started.append(event.source)


def _ticket(tid="PE-412", **over) -> dict:
    ticket = {
        "id": tid,
        "team": tid.split("-")[0],
        "title": f"Work on {tid}",
        "state": "Todo",
        "url": f"https://linear.app/acme/issue/{tid}",
        "updated_at": "2026-09-09T10:00:00Z",
    }
    ticket.update(over)
    return ticket


async def _open(app, buckets, result=None, routes=None):
    callback = result.append if result is not None else None
    await app.push_screen(TicketsScreen(buckets, routes), callback)


def _ticket_cells(app) -> list[str]:
    """Every Ticket-column cell, as painted."""
    table = app.screen.query_one(DataTable)
    return [
        str(table.get_cell_at(Coordinate(row, 0))) for row in range(table.row_count)
    ]


# ── the spawn source ────────────────────────────────────────────────────────


@pytest.mark.covers("ticket-inbox.start~1")
def test_source_prefers_the_url():
    """A GitHub issue's `owner/repo#N` id doesn't classify; its URL does."""
    assert ticket_source(_ticket()) == "https://linear.app/acme/issue/PE-412"
    gh = _ticket("acme/widgets#77", url="https://github.com/acme/widgets/issues/77")
    assert ticket_source(gh) == "https://github.com/acme/widgets/issues/77"


@pytest.mark.covers("ticket-inbox.start~1")
def test_source_falls_back_to_the_id():
    assert ticket_source(_ticket(url="")) == "PE-412"
    assert ticket_source({"id": "PE-1"}) == "PE-1"


@pytest.mark.covers("ticket-inbox.start~1")
def test_source_of_an_empty_ticket_is_empty():
    assert ticket_source({}) == ""


@pytest.mark.covers("ticket-inbox.start~1")
@pytest.mark.asyncio
async def test_enter_starts_the_ticket_without_closing_the_inbox():
    """The inbox is a list you work down: popping it on the first enter made
    starting a second ticket a re-open and a re-fold."""
    app: _Host = _Host()
    result: list = []
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket()]}, result)
        await pilot.pause()
        await pilot.press("down")  # off the org header, onto the ticket
        await pilot.press("enter")
        await pilot.pause()
        assert app.started == ["https://linear.app/acme/issue/PE-412"]
        assert isinstance(app.screen, TicketsScreen)
    assert result == []


@pytest.mark.covers("ticket-inbox.start~1")
@pytest.mark.asyncio
async def test_a_started_row_says_so_and_a_second_enter_does_nothing():
    """`cockpit new` attaches to an existing worktree, but it runs detached — so
    a double-tap has both children find none and the loser cuts a `-2`."""
    app: _Host = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket()]})
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        assert str(table.get_cell_at(Coordinate(1, 2))) == STARTED_STATE
        await pilot.press("enter")
        await pilot.pause()
        assert len(app.started) == 1


@pytest.mark.covers("ticket-inbox.start~1")
@pytest.mark.asyncio
async def test_releasing_a_ticket_gives_the_row_its_state_back():
    """The mark is optimistic — an unroutable ticket and a cancelled repo picker
    both decline after the keypress, and would otherwise read as started."""
    app: _Host = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket()]})
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        screen = app.screen
        assert isinstance(screen, TicketsScreen)
        screen.release("https://linear.app/acme/issue/PE-412")
        await pilot.pause()
        table = screen.query_one(DataTable)
        assert str(table.get_cell_at(Coordinate(1, 2))) == "Todo"
        await pilot.press("enter")
        await pilot.pause()
        assert len(app.started) == 2


@pytest.mark.covers("ticket-inbox.start~1")
@pytest.mark.asyncio
async def test_a_started_row_keeps_its_mark_across_a_fold():
    """`_started` is keyed by source, not by a row key a rebuild reissues."""
    app: _Host = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket()]})
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("up")
        await pilot.press("enter")  # fold the org
        await pilot.press("enter")  # and open it again
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        assert str(table.get_cell_at(Coordinate(1, 2))) == STARTED_STATE


# ── rows ────────────────────────────────────────────────────────────────────


@pytest.mark.covers("ticket-inbox.rows~1")
@pytest.mark.asyncio
async def test_one_ticket_under_two_orgs_keeps_both_rows():
    """Two orgs sharing a credential and a key both list it; an id-only row key
    would silently collapse the second into the first."""
    app = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket("PE-1")], "other": [_ticket("PE-1")]})
        await pilot.pause()
        await pilot.press("enter")  # open the first org
        await pilot.press("down")
        await pilot.press("down")  # onto the second org's header
        await pilot.press("enter")
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        assert table.row_count == 4  # two headers, two tickets


@pytest.mark.covers("ticket-inbox.rows~1")
@pytest.mark.asyncio
async def test_a_ticket_with_no_id_is_skipped():
    app = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket("PE-1"), {"title": "orphan"}]})
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        assert table.row_count == 2  # header + the one real ticket


@pytest.mark.asyncio
@pytest.mark.covers("tickets-screen.widths~1")
async def test_a_revealed_title_is_not_clipped_to_its_column_label():
    """Opening a fold must not paint the new rows at the pre-fold width.

    `DataTable` widens an auto column from its cells in `_update_dimensions`,
    which runs on idle — so a paint that beats it caches every Title clipped to
    the width of `Title` itself, and only the row under the mouse re-renders,
    hover being part of the cell cache key. Hence the explicit widths: the
    rebuild below deliberately never yields.
    """
    app = _Host()
    title = "Drop spatie/laravel-sitemap for a DB"
    async with app.run_test() as pilot:
        await _open(app, {"a": [_ticket(title=title)], "b": [_ticket("W-1")]})
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        screen = app.screen
        assert isinstance(screen, TicketsScreen)
        screen._open.add("a")
        screen._rebuild()
        widths = [c.get_render_width(table) for c in table.ordered_columns]
        cell = table.get_cell_at(Coordinate(1, 1)).plain
    assert cell == title
    assert widths[1] >= len(title)


@pytest.mark.covers("ticket-inbox.neutralized~1")
@pytest.mark.asyncio
async def test_tracker_text_is_neutralized():
    """A title is written by whoever filed the ticket — an ESC in it would paint
    a second hyperlink over a row cockpit never named."""
    app = _Host()
    hostile = _ticket(title="\x1b]8;;https://evil\x07Fix login\x1b]8;;\x07")
    async with app.run_test() as pilot:
        await _open(app, {"acme": [hostile]})
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        title = table.get_cell_at(Coordinate(1, 1)).plain
    assert "\x1b" not in title
    assert "\x07" not in title
    assert "Fix login" in title


# ── age ─────────────────────────────────────────────────────────────────────


# ── routing markers ─────────────────────────────────────────────────────────
#
# The screen is *handed* the candidate names — it reads no config, so a marker
# costs nothing per repaint. Stage one only, which is why a marked row is a
# prediction the app re-checks before it acts.


@pytest.mark.covers("ticket-inbox.markers~1")
@pytest.mark.asyncio
async def test_a_marker_is_one_cell_in_the_handle_budget_and_there_is_no_repo_column():
    from rich.cells import cell_len

    assert cell_len(AMBIGUOUS_MARK) == cell_len(UNROUTABLE_MARK) == 1
    app: _Host = _Host()
    long_id = "PLAT-" + "9" * 40
    async with app.run_test() as pilot:
        await _open(
            app,
            {"platform": [_ticket(long_id), _ticket("NOPE-1")]},
            routes={long_id: ["infra", "cluster"], "NOPE-1": []},
        )
        await pilot.pause()
        table = app.screen.query_one(DataTable)
        labels = [str(c.label) for c in table.columns.values()]
        assert "Repo" not in labels and labels[0] == "Ticket"
        cells = _ticket_cells(app)
        assert cell_len(cells[1]) <= _TICKET_MAX + 1  # ambiguous, over-long id
        assert cell_len(cells[2]) <= _TICKET_MAX + 1
        assert cells[1].count(AMBIGUOUS_MARK) == 1
        assert cells[2].count(UNROUTABLE_MARK) == 1
        assert labels == ["Ticket", "Title", "State", "Age"]


@pytest.mark.covers("ticket-inbox.markers~1")
@pytest.mark.asyncio
async def test_a_cleanly_routed_ticket_carries_no_marker():
    """The common row. A marker on every row would be a Repo column by another
    name, which is the thing this deliberately is not."""
    app: _Host = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket("PE-1")]}, routes={"PE-1": ["widgets"]})
        await pilot.pause()
        assert AMBIGUOUS_MARK not in _ticket_cells(app)[1]
        assert UNROUTABLE_MARK not in _ticket_cells(app)[1]


@pytest.mark.covers("ticket-inbox.markers~1")
@pytest.mark.asyncio
async def test_several_candidates_mark_the_row_ambiguous():
    app: _Host = _Host()
    async with app.run_test() as pilot:
        await _open(
            app,
            {"platform": [_ticket("PLAT-77")]},
            routes={"PLAT-77": ["infra", "cluster"]},
        )
        await pilot.pause()
        assert AMBIGUOUS_MARK in _ticket_cells(app)[1]


@pytest.mark.covers("ticket-inbox.markers~1")
@pytest.mark.asyncio
async def test_no_candidate_marks_the_row_unroutable():
    """`publish` unions scopes across a credential group, so a bucket can hold a
    ticket no repo in it claims. Those rows spawn nowhere, and used to say so
    only after enter."""
    app: _Host = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket("OTHER-9")]}, routes={"OTHER-9": []})
        await pilot.pause()
        assert UNROUTABLE_MARK in _ticket_cells(app)[1]


@pytest.mark.covers("ticket-inbox.markers~1")
@pytest.mark.asyncio
async def test_a_ticket_outside_stage_one_is_marked_with_nothing():
    """Absent from the map is not the same as matching nothing: a Trello card
    carries no key to match on, so `!` there would be a lie."""
    app: _Host = _Host()
    async with app.run_test() as pilot:
        await _open(app, {"acme": [_ticket("6rm3JJPY")]}, routes={})
        await pilot.pause()
        cell = _ticket_cells(app)[1]
        assert AMBIGUOUS_MARK not in cell and UNROUTABLE_MARK not in cell


@pytest.mark.asyncio
@pytest.mark.covers("tickets-screen.widths~1")
async def test_a_marker_never_widens_the_ticket_column():
    """The widths are explicit for a paid-for reason — auto-sizing caches the
    wrong width on a fold — so the marker comes out of the handle's budget."""
    app: _Host = _Host()
    long_id = "PLAT-" + "9" * 40
    async with app.run_test() as pilot:
        await _open(
            app,
            {"platform": [_ticket(long_id)]},
            routes={long_id: ["infra", "cluster"]},
        )
        await pilot.pause()
        assert len(_ticket_cells(app)[1]) <= _TICKET_MAX + 1
