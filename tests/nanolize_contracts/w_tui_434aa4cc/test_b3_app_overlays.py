import pytest
from textual.screen import Screen

from cockpit.tui.app import CockpitApp
from cockpit.tui.widgets.config_screen import ConfigScreen

pytestmark = pytest.mark.asyncio


def top_screen(app: CockpitApp) -> Screen:
    return app.screen


def make_app():
    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        return None

    def fast():
        return None

    return CockpitApp(slow_tick=slow, fast_tick=fast, slow_secs=300, fast_secs=30)


async def test_show_output_opens_config_screen_and_escape_closes_it():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        base = len(app.screen_stack)
        app.action_show_output()
        await pilot.pause()
        assert isinstance(app.screen, ConfigScreen)
        assert len(app.screen_stack) == base + 1
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(top_screen(app), ConfigScreen)
        assert len(app.screen_stack) == base


async def test_escape_is_noop_on_base_screen():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        depth = len(app.screen_stack)
        await pilot.press("escape")
        await pilot.pause()
        assert len(app.screen_stack) == depth
