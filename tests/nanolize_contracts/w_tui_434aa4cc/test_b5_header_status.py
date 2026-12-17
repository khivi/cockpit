from cockpit.tui.widgets.header_bar import (
    FAST_GLYPH,
    OFF,
    RUNNING,
    SLOW_GLYPH,
    WAITING,
    status_text,
)


def slow_only(seconds):
    return status_text(seconds, OFF)


def test_waiting_sentinel():
    assert slow_only(WAITING) == f"{SLOW_GLYPH} waiting"


def test_off_sentinel():
    assert slow_only(OFF) == f"{SLOW_GLYPH} off"


def test_running_sentinel():
    assert slow_only(RUNNING) == f"{SLOW_GLYPH} running…"


def test_countdowns():
    assert slow_only(0) == f"{SLOW_GLYPH} 0:00"
    assert slow_only(65) == f"{SLOW_GLYPH} 1:05"
    assert slow_only(300) == f"{SLOW_GLYPH} 5:00"


def test_fast_tick_appended_and_step_names_running():
    assert status_text(65, 20) == f"{SLOW_GLYPH} 1:05   {FAST_GLYPH} 0:20"
    assert (
        status_text(RUNNING, WAITING, "sync")
        == f"{SLOW_GLYPH} sync   {FAST_GLYPH} waiting"
    )
