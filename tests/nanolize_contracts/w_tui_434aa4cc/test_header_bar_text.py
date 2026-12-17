from cockpit.tui.widgets.header_bar import (
    FAST_GLYPH,
    OFF,
    RUNNING,
    SLOW_GLYPH,
    WAITING,
    brand_text,
    build_tooltip,
    repo_text,
    status_text,
)
from cockpit.tui.widgets.worktree_table import column_labels, snoozed_row_key


def test_status_text_countdowns():
    assert status_text(65, 5) == f"{SLOW_GLYPH} 1:05   {FAST_GLYPH} 0:05"
    assert status_text(0, 600) == f"{SLOW_GLYPH} 0:00   {FAST_GLYPH} 10:00"


def test_status_text_sentinels():
    assert status_text(RUNNING, OFF) == f"{SLOW_GLYPH} running…"
    assert (
        status_text(WAITING, RUNNING) == f"{SLOW_GLYPH} waiting   {FAST_GLYPH} running…"
    )
    assert status_text(OFF, WAITING) == f"{SLOW_GLYPH} off   {FAST_GLYPH} waiting"


def test_status_text_slow_step_only_while_running():
    assert status_text(RUNNING, OFF, "fetch") == f"{SLOW_GLYPH} fetch"
    assert status_text(5, OFF, "fetch") == f"{SLOW_GLYPH} 0:05"
    assert status_text(RUNNING, OFF, "a[b]") == f"{SLOW_GLYPH} a\\[b]"


def test_build_tooltip():
    plain = build_tooltip(5, 5).split("\n")
    assert len(plain) == 2
    assert plain[0].startswith(SLOW_GLYPH) and plain[1].startswith(FAST_GLYPH)
    t = build_tooltip(RUNNING, OFF).split("\n")
    assert t[2:] == [
        "The slow tick is running right now.",
        "The fast tick is disabled.",
    ]
    t = build_tooltip(WAITING, 3).split("\n")
    assert t[2:] == [
        "The slow tick is waiting on the tick lock — the other tick is currently running."
    ]


def test_repo_text():
    assert repo_text("", "red").plain == ""
    assert repo_text("api", None).plain == "▪ api"
    assert repo_text("api", "no-such-colour").plain == "▪ api"


def test_brand_text():
    t = brand_text("1.2.3", "")
    assert t.plain == "cockpit 1.2.3"
    assert brand_text("", "").plain == "cockpit"
    linked = brand_text("1.0", "https://x.test/n")
    assert linked.plain == "cockpit 1.0"
    assert any("https://x.test/n" in str(s.style) for s in linked.spans)
    assert not any("link" in str(s.style) for s in t.spans)


def test_column_labels_and_snooze_key():
    base = column_labels(show_tickets=False)
    assert len(column_labels(show_tickets=True)) > len(base)
    assert len(column_labels(show_tickets=False, show_cost=True)) > len(base)
    assert snoozed_row_key("a") != snoozed_row_key("b")
    assert snoozed_row_key("a") == snoozed_row_key("a")
