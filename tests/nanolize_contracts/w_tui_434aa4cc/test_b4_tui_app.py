import pytest
from textual.app import App
from textual.widgets import Static

from cockpit.tui.app import CockpitApp, FEATURE_GUIDE_URL, RELEASE_NOTES_URL
from cockpit.tui.widgets.footer_bar import FooterBar
from cockpit.tui.widgets.header_bar import HeaderBar


def make_app():
    return CockpitApp(
        slow_tick=lambda on_repo_done=None, only_repo=None, on_progress=None: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=True,
    )


class RecordingApp(CockpitApp):
    opened: list = []

    def open_url(self, url, *args, **kwargs):
        self.opened.append(url)


@pytest.mark.asyncio
async def test_release_notes_action_opens_the_unpinned_releases_index():
    app = RecordingApp(
        slow_tick=lambda on_repo_done=None, only_repo=None, on_progress=None: None,
        fast_tick=lambda: None,
        slow_secs=300,
        fast_secs=30,
        dry=True,
    )
    app.opened = []
    async with app.run_test() as pilot:
        await pilot.pause()
        app.action_open_release_notes()
        await pilot.pause()
    assert app.opened == [RELEASE_NOTES_URL]
    assert app.opened[0] == "https://github.com/khivi/cockpit/releases"
    assert "/tag/" not in app.opened[0]


def test_feature_guide_url_constant_is_unpinned():
    assert "/blob/main/" in FEATURE_GUIDE_URL
    assert FEATURE_GUIDE_URL.startswith("https://")


def test_release_notes_url_is_the_unpinned_index():
    assert RELEASE_NOTES_URL == "https://github.com/khivi/cockpit/releases"
    assert "/tag/" not in RELEASE_NOTES_URL


@pytest.mark.asyncio
async def test_header_advertises_the_menu_and_footer_does_not():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        menu = app.query_one("#header-menu", Static)
        assert str(menu.render()) == HeaderBar.MENU_LABEL
        region = app.screen.find_widget(menu).region
        meta = app.screen.get_style_at(region.x, region.y).meta
        assert meta.get("@click") == "app.command_palette"
        assert "^P" not in HeaderBar.MENU_LABEL
        assert "ctrl+p" in HeaderBar.MENU_TOOLTIP
        assert "command_palette" not in app.query_one(FooterBar).global_text
        app.query_one(FooterBar).set_row_state(frozenset())
        await pilot.pause()
        assert str(menu.render()) == HeaderBar.MENU_LABEL


@pytest.mark.asyncio
async def test_footer_key_hover_explains_that_key():
    app = make_app()
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(FooterBar)
        row = app.query_one("#footer-row")
        region = app.screen.find_widget(row).region
        seen = set()
        columns = []
        for x in range(region.x, region.x + region.width):
            meta = app.screen.get_style_at(x, region.y).meta
            columns.append((x, "@click" in meta))
            action = str(meta.get("@click", "")).removeprefix("app.")
            if action not in FooterBar.TOOLTIPS:
                continue
            await pilot.hover("#footer-row", offset=(x - region.x, 0))
            assert footer.tooltip == FooterBar.TOOLTIPS[action], action
            seen.add(action)
        assert {"open_pr", "close_row"} <= seen
        on_key = next(x for x, hit in columns if hit)
        gap = next(x for x, hit in columns if not hit and x > on_key)
        await pilot.hover("#footer-row", offset=(on_key - region.x, 0))
        assert footer.tooltip is not None
        await pilot.hover("#footer-row", offset=(gap - region.x, 0))
        assert footer.tooltip is None


class FooterHost(App):
    def compose(self):
        yield FooterBar(CockpitApp.BINDINGS, show_tickets=True, backend="cmux")


@pytest.mark.asyncio
async def test_footer_key_hover_explains_focus_row_on_cmux_backend():
    app = FooterHost()
    async with app.run_test() as pilot:
        await pilot.pause()
        footer = app.query_one(FooterBar)
        row = app.query_one("#footer-row")
        region = app.screen.find_widget(row).region
        seen = set()
        for x in range(region.x, region.x + region.width):
            meta = app.screen.get_style_at(x, region.y).meta
            action = str(meta.get("@click", "")).removeprefix("app.")
            if action not in FooterBar.TOOLTIPS:
                continue
            await pilot.hover("#footer-row", offset=(x - region.x, 0))
            assert footer.tooltip == FooterBar.TOOLTIPS[action], action
            seen.add(action)
        assert "focus_row" in seen
