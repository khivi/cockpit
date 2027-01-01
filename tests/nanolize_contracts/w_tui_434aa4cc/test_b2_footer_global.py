import pytest

from cockpit.tui.app import FEATURE_GUIDE_URL, CockpitApp
from cockpit.tui.widgets.footer_bar import FooterBar

pytestmark = pytest.mark.asyncio


def make_app():
    def slow(on_repo_done=None, only_repo=None, on_progress=None):
        return None

    def fast():
        return None

    return CockpitApp(slow_tick=slow, fast_tick=fast, slow_secs=300, fast_secs=30)


async def test_footer_global_group_orders_hide_new_first():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        gt = app.query_one(FooterBar).global_text
        assert gt.index("Hide") < gt.index("New") < gt.index("Sync")
        assert gt.index("Sync") < gt.index("Quit")


async def test_footer_advertises_day_in_place_of_failed_spawns():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        gt = app.query_one(FooterBar).global_text
        assert "app.brief" in gt and "Day" in gt
        assert "app.spawn_failures" not in gt
        keys = {b[0]: b[1] for b in CockpitApp.BINDINGS if isinstance(b, tuple)}
        assert keys["d"] == "brief" and keys["F"] == "spawn_failures"
        assert "b" not in keys


async def test_footer_advertises_sync_but_not_output():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        fb = app.query_one(FooterBar)
        assert "Sync" in fb.global_text and "Output" not in fb.global_text
        actions = {b[1] for b in CockpitApp.BINDINGS if isinstance(b, tuple)}
        assert "sync" in actions and "show_output" not in actions


async def test_feature_guide_url_constant_is_unpinned():
    assert "/blob/main/" in FEATURE_GUIDE_URL
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one(FooterBar).global_text
