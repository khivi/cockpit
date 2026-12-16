import pytest
from textual.app import App

from cockpit.tui.app import CockpitApp
from cockpit.tui.widgets.footer_bar import FooterBar
from cockpit.tui.widgets.worktree_table import (
    FOLD_CAP,
    HEADER_CAP,
    HIDDEN_CAP,
    PARKED_CAP,
    SNOOZED_CAP,
)

pytestmark = pytest.mark.asyncio


class HostApp(App):
    def __init__(self, backend="cmux", show_tickets=True):
        super().__init__()
        self.footer_bar = FooterBar(
            CockpitApp.BINDINGS, show_tickets=show_tickets, backend=backend, id="footer"
        )

    def compose(self):
        yield self.footer_bar


async def texts(caps="unset", backend="cmux", show_tickets=True):
    app = HostApp(backend=backend, show_tickets=show_tickets)
    async with app.run_test() as pilot:
        await pilot.pause()
        fb = app.query_one(FooterBar)
        if caps != "unset":
            fb.set_row_state(caps)
            await pilot.pause()
        return fb.row_text, fb.global_text


async def test_footer_groups_row_keys_left_global_right():
    row, glob = await texts()
    assert "Focus" in row and "Close" in row
    assert "New" in glob and "Quit" in glob
    assert "Focus" not in glob and "Quit" not in row


async def test_footer_merges_close_and_force_into_one_segment():
    row, _ = await texts()
    assert row.count("Close") == 1
    assert "app.close_row" in row and "app.force_close_row" in row
    assert "[/]/[@click=app.force_close_row]" in row
    assert "Force" not in row


async def test_footer_global_group_orders_hide_new_first():
    _, glob = await texts()
    assert glob.index("Hide") < glob.index("New") < glob.index("Sync")
    assert glob.index("Sync") < glob.index("Quit")


async def test_footer_advertises_day_not_failed_spawns_or_output():
    _, glob = await texts()
    assert "app.brief" in glob and "Day" in glob
    assert "app.spawn_failures" not in glob
    assert "Sync" in glob and "Output" not in glob
    keys = {b[0]: b[1] for b in CockpitApp.BINDINGS if isinstance(b, tuple)}
    assert keys["d"] == "brief" and keys["F"] == "spawn_failures"
    assert "b" not in keys
    actions = {b[1] for b in CockpitApp.BINDINGS if isinstance(b, tuple)}
    assert "sync" in actions and "show_output" not in actions


async def test_footer_ticket_keys_follow_show_tickets():
    row, glob = await texts(show_tickets=False)
    assert "Ticket" not in row and "Tickets" not in glob
    row, glob = await texts(show_tickets=True)
    assert "app.open_ticket" in row and "app.ticket_inbox" in glob


async def test_footer_gates_row_keys_on_capabilities():
    row, _ = await texts(frozenset())
    assert "app.open_pr" not in row and "app.open_ticket" not in row
    assert "app.mute_row" not in row
    row, _ = await texts(frozenset({"pr"}))
    assert "app.open_pr" in row and "app.mute_row" in row
    assert "app.open_ticket" not in row
    row, _ = await texts(frozenset({"pr", "ticket"}))
    assert "app.open_ticket" in row


async def test_footer_caps_sequence_changes_then_resets():
    app = HostApp()
    async with app.run_test() as pilot:
        await pilot.pause()
        fb = app.query_one(FooterBar)
        full = fb.row_text
        fb.set_row_state(frozenset())
        await pilot.pause()
        assert fb.row_text != full and "app.open_pr" not in fb.row_text
        fb.set_row_state(None)
        await pilot.pause()
        assert fb.row_text == full


async def test_footer_hides_all_row_keys_on_group_header():
    row, glob = await texts(frozenset({HEADER_CAP}))
    assert "app.ask_row" in row and "Ask repo" in row
    for gone in ("focus_row", "open_pr", "open_ticket", "close_row", "mute_row", "snooze_row"):
        assert f"app.{gone}" not in row
    assert "Quit" in glob


async def test_footer_hide_key_shows_only_on_repo_rows():
    for caps in (
        frozenset({HEADER_CAP}),
        frozenset({HEADER_CAP, HIDDEN_CAP}),
        frozenset({HEADER_CAP, PARKED_CAP}),
        None,
    ):
        _, glob = await texts(caps)
        assert "app.hide_repo" in glob
    _, glob = await texts(frozenset({"pr", "workspace"}))
    assert "app.hide_repo" not in glob


async def test_footer_hide_label_follows_row_kind():
    _, glob = await texts(frozenset({HEADER_CAP, HIDDEN_CAP}))
    assert "Reveal" in glob
    _, glob = await texts(frozenset({HEADER_CAP, PARKED_CAP}))
    assert "Unhide" in glob
    _, glob = await texts(frozenset({HEADER_CAP}))
    assert "Hide" in glob


async def test_footer_mute_label_flips_to_unmute_when_muted():
    row, _ = await texts(frozenset({"pr"}))
    assert "Mute" in row and "Unmute" not in row
    row, _ = await texts(frozenset({"pr", "muted"}))
    assert "Unmute" in row


async def test_footer_snooze_label_flips_to_wake_when_snoozed():
    row, _ = await texts(frozenset({"pr"}))
    assert "Snooze" in row and "Wake" not in row
    row, _ = await texts(frozenset({"pr", "snoozed"}))
    assert "Wake" in row
    row, _ = await texts(frozenset({"workspace"}))
    assert "app.snooze_row" not in row


async def test_footer_fold_row_keeps_only_fold_keys():
    row, _ = await texts(frozenset({SNOOZED_CAP, FOLD_CAP}))
    assert "app.snooze_row" in row and "Expand" in row
    assert "app.ask_snoozed" in row
    assert "app.focus_row" not in row and "app.open_pr" not in row


async def test_footer_ask_snoozed_needs_fold_cap():
    row, _ = await texts(None)
    assert "app.ask_snoozed" not in row
    row, _ = await texts(frozenset({"pr", "workspace"}))
    assert "app.ask_snoozed" not in row
    row, _ = await texts(frozenset({HEADER_CAP, FOLD_CAP}))
    assert "app.ask_snoozed" in row


async def test_footer_backend_gating():
    row, _ = await texts(frozenset({"workspace"}), backend="cmux")
    assert "app.focus_row" in row and "app.ask_row" in row
    row, _ = await texts(frozenset({"workspace"}), backend="limux")
    assert "app.focus_row" in row and "app.ask_row" not in row
    row, _ = await texts(frozenset(), backend="limux")
    assert "app.focus_row" in row
    row, _ = await texts(frozenset({"workspace"}), backend="none")
    assert "app.focus_row" not in row and "app.ask_row" not in row


async def test_footer_ask_needs_workspace_on_cmux():
    row, _ = await texts(frozenset())
    assert "app.ask_row" not in row
    row, _ = await texts(frozenset({"workspace"}))
    assert "app.ask_row" in row


async def test_footer_hides_close_on_workspaceless_primary_checkout():
    row, _ = await texts(frozenset({"primary"}))
    assert "app.close_row" not in row and "app.force_close_row" not in row
    row, _ = await texts(frozenset({"primary", "workspace"}))
    assert "app.close_row" in row and "app.force_close_row" in row
    row, _ = await texts(frozenset())
    assert "app.close_row" in row and "app.force_close_row" in row
