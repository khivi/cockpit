from __future__ import annotations

import pytest

from cockpit.tui.app import CockpitApp
from cockpit.tui.widgets.config_screen import ConfigScreen
from cockpit.tui.widgets.footer_bar import FooterBar

pytestmark = pytest.mark.asyncio


def make_app():
    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        return None

    def fast():
        return None

    return CockpitApp(slow_tick=slow, fast_tick=fast, slow_secs=300, fast_secs=30)


async def test_escape_is_noop_on_base_screen():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        depth = len(app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == depth


async def test_show_output_opens_overlay_and_escape_closes():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_show_output()
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ConfigScreen)


async def test_footer_advertises_sync_but_not_output():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        fb = app.query_one(FooterBar)
        assert "Sync" in fb.global_text
        assert "Output" not in fb.global_text
