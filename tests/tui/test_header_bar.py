"""Tests for the HeaderBar widget (cockpit/tui/widgets/header_bar.py).

`_fmt` and `build_tooltip` are pure functions — tested directly with no app
needed. One headless `App.run_test()` test proves the reactive watcher wiring
actually updates `self.tooltip` (not just at mount), per AGENTS.md's TUI test
style: drive the widget's own scheduling/state, not the reconcile cycle.
"""

from __future__ import annotations

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult
from textual.widgets import Static

from cockpit.tui.widgets.header_bar import (
    FAST_GLYPH,
    SLOW_GLYPH,
    HeaderBar,
    brand_text,
    build_tooltip,
)

# --- _fmt: sentinel decoding + normal countdowns -----------------------------


# --- build_tooltip: pure function --------------------------------------------


# --- status_text: pure function ----------------------------------------------


@pytest.mark.covers("header.tick-glyphs~1")
def test_the_tooltip_is_the_legend_for_the_two_tick_glyphs():
    # The bar names each tick by glyph alone, so the tooltip is the only place
    # the mapping is spelled out. Drop a glyph from the prose and the counters
    # become two unlabelled numbers.
    tooltip = build_tooltip(65, 20)
    assert f"{SLOW_GLYPH} Slow tick" in tooltip
    assert f"{FAST_GLYPH} Fast tick" in tooltip


@pytest.mark.covers("header.tick-glyphs~1")
def test_the_two_tick_glyphs_are_the_same_cell_width():
    # They sit in one right-anchored segment. Equal width means a font that
    # disagrees with `cell_len` shifts the whole segment rather than splitting
    # the pair's alignment against itself.
    assert cell_len(SLOW_GLYPH) == cell_len(FAST_GLYPH)


# --- brand_text: pure function -----------------------------------------------


@pytest.mark.covers("header.brand~1")
def test_brand_text_links_to_the_release_notes():
    linked = brand_text("9.9.9", "https://example.test/releases")
    links = [str(s.style) for s in linked.spans if "link" in str(s.style)]
    # Exactly the handed URL (not a prefix of a longer one), on the version.
    assert links
    assert {style.split("link ", 1)[1] for style in links} == {
        "https://example.test/releases"
    }
    for span in linked.spans:
        if "link" in str(span.style):
            assert "9.9.9" in linked.plain[span.start : span.end]
    other = brand_text("9.9.9", "https://example.test/releases/v2")
    assert {
        str(s.style).split("link ", 1)[1] for s in other.spans if "link" in str(s.style)
    } == {"https://example.test/releases/v2"}


@pytest.mark.covers("header.brand~1")
def test_brand_text_carries_no_link_when_no_url_is_supplied():
    assert not any("link" in str(span.style) for span in brand_text("9.9.9", "").spans)


# --- repo_text: pure function ------------------------------------------------


# --- the four segments --------------------------------------------------------


class _HeaderBarHarness(App[None]):
    def compose(self) -> ComposeResult:
        yield HeaderBar()


@pytest.mark.covers("header.teardown-safe~1")
@pytest.mark.asyncio
async def test_a_countdown_assignment_after_teardown_does_not_raise():
    # The other end of the widget's life: `is_mounted` is never cleared, so it
    # still reads True once teardown has pruned the children — a late watcher
    # then queried a child that was gone and raised NoMatches out of the app's
    # reactive assignment. Flaky rather than deterministic (it needs the timer
    # to land inside the shutdown window), and it failed CI on a release PR.
    app = _HeaderBarHarness()
    async with app.run_test() as pilot:
        await pilot.pause()
        bar = app.query_one(HeaderBar)
    assert bar.is_mounted and not bar.children  # the window the guard covers
    bar.slow_remaining = 297
    bar.repo_name = "cockpit"
    bar.version_text = "2.27.0"


@pytest.mark.asyncio
@pytest.mark.covers("header.countdowns~1")
async def test_the_countdowns_do_not_move_when_the_cursor_changes_repo():
    # The anchoring invariant: the repo is the only segment whose width changes
    # while the app runs, so it owns the flexible slot and everything right of
    # it stays pinned to the right edge. Give the countdowns that slot instead
    # and they slide sideways on every arrow key.
    app = _HeaderBarHarness()
    async with app.run_test(size=(120, 24)) as pilot:
        await pilot.pause()
        bar = app.query_one(HeaderBar)
        bar.repo_name = "a"
        await pilot.pause()
        before = app.query_one("#header-status", Static).region.x

        bar.repo_name = "a-very-considerably-longer-repo-name"
        await pilot.pause()
        assert app.query_one("#header-status", Static).region.x == before


# --- watcher wiring: proves the tooltip updates on reactive change, not just
# --- at mount -----------------------------------------------------------------
