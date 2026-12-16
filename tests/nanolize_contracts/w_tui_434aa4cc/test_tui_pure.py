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
from cockpit.tui.widgets.tickets_screen import ticket_source
from cockpit.tui.widgets.worktree_table import column_labels, snoozed_row_key


def test_status_text_countdowns():
    assert status_text(65, 5) == f"{SLOW_GLYPH} 1:05   {FAST_GLYPH} 0:05"
    assert status_text(0, 600) == f"{SLOW_GLYPH} 0:00   {FAST_GLYPH} 10:00"


def test_status_text_sentinels():
    assert status_text(RUNNING, OFF) == f"{SLOW_GLYPH} running…"
    assert status_text(WAITING, WAITING) == f"{SLOW_GLYPH} waiting   {FAST_GLYPH} waiting"
    assert status_text(10, RUNNING).endswith(f"{FAST_GLYPH} running…")


def test_status_text_slow_step_only_while_running():
    assert status_text(RUNNING, OFF, "fetching") == f"{SLOW_GLYPH} fetching"
    assert status_text(30, OFF, "fetching") == f"{SLOW_GLYPH} 0:30"
    assert status_text(RUNNING, OFF, "") == f"{SLOW_GLYPH} running…"


def test_build_tooltip_plain_and_sentinels():
    plain = build_tooltip(10, 10).split("\n")
    assert len(plain) == 2
    assert plain[0].startswith(SLOW_GLYPH)
    assert plain[1].startswith(FAST_GLYPH)
    assert build_tooltip(RUNNING, 5).split("\n")[2:] == [
        "The slow tick is running right now."
    ]
    assert build_tooltip(5, OFF).split("\n")[2:] == ["The fast tick is disabled."]
    assert build_tooltip(WAITING, OFF).split("\n")[2:] == [
        "The slow tick is waiting on the tick lock — the other tick is currently running.",
        "The fast tick is disabled.",
    ]


def test_repo_text():
    assert repo_text("", "red").plain == ""
    assert repo_text("proj", None).plain == "▪ proj"
    assert repo_text("proj", "no-such-colour").plain == "▪ proj"


def test_brand_text():
    t = brand_text("1.2.3", "")
    assert t.plain == "cockpit 1.2.3"
    assert brand_text("", "").plain == "cockpit"
    linked = brand_text("1.2.3", "https://example.com/x")
    assert linked.plain == "cockpit 1.2.3"
    assert any("https://example.com/x" in str(s.style) for s in linked.spans)
    assert not t.spans or not any("link" in str(s.style) for s in t.spans)


def test_column_labels():
    base = column_labels(show_tickets=False)
    assert base[0] == "Workspace" and base[-2:] == ("Author", "Title")
    assert "Ticket" not in base
    t = column_labels(show_tickets=True)
    assert len(t) == len(base) + 2
    assert t[t.index("Ticket") + 2 :] == ("Author", "Title")
    c = column_labels(show_tickets=True, show_cost=True)
    assert c[-1] == "$" and c[:-1] == t
    assert column_labels(show_tickets=False, show_cost=True) == base + ("$",)


def test_snoozed_row_key():
    assert snoozed_row_key("a").endswith("a")
    assert snoozed_row_key("a") != snoozed_row_key("b")
    assert snoozed_row_key("a") == snoozed_row_key("a")


def test_ticket_source():
    assert ticket_source({"url": "http://u", "id": "X-1"}) == "http://u"
    assert ticket_source({"id": "X-1"}) == "X-1"
    assert ticket_source({"url": "", "id": "X-1"}) == "X-1"
    assert ticket_source({"url": None, "id": 7}) == "7"
    assert ticket_source({}) == ""
