from cockpit.tui.widgets.header_bar import (
    OFF,
    RUNNING,
    WAITING,
    build_tooltip,
    status_text,
)
from cockpit.tui.widgets.worktree_table import column_labels, snoozed_row_key


def test_column_labels_pinned():
    base = ("Workspace", "✋", "PR", "✎", "📝", "🔀", "CI", "💬", "Author", "Title")
    assert column_labels(show_tickets=False) == base
    assert column_labels(show_tickets=True, show_cost=True) == (
        "Workspace",
        "✋",
        "PR",
        "✎",
        "📝",
        "🔀",
        "CI",
        "💬",
        "Ticket",
        "📍",
        "Author",
        "Title",
        "$",
    )


def test_snoozed_key_per_repo():
    assert snoozed_row_key("R") == "\x00snz:R"
    assert snoozed_row_key("R") != snoozed_row_key("S")


def test_status_text_values():
    assert status_text(0, 0) == "🐢 0:00   🐇 0:00"
    assert status_text(65, OFF) == "🐢 1:05"
    assert status_text(RUNNING, OFF) == "🐢 running…"
    assert status_text(WAITING, 5) == "🐢 waiting   🐇 0:05"
    assert status_text(59, 60) == "🐢 0:59   🐇 1:00"
    assert status_text(RUNNING, OFF, "step") == "🐢 step"


def test_tooltip_decodes_sentinels():
    lines = build_tooltip(WAITING, OFF).split("\n")
    assert len(lines) == 4
    assert (
        lines[2]
        == "The slow tick is waiting on the tick lock — the other tick is currently running."
    )
    assert lines[3] == "The fast tick is disabled."
    assert len(build_tooltip(30, 10).split("\n")) == 2
