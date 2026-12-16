import asyncio

from textual.app import App
from textual.widgets import Input, Static

from cockpit.tui.widgets.ask_screen import AskScreen


class Host(App):
    def __init__(self, screen):
        super().__init__()
        self.screen_obj = screen
        self.results = []

    def on_mount(self):
        self.push_screen(self.screen_obj, self.results.append)


def run_keys(initial, keys, target="row"):
    async def go():
        app = Host(AskScreen(target, initial))
        async with app.run_test() as pilot:
            await pilot.pause()
            for k in keys:
                await pilot.press(*k) if isinstance(k, tuple) else await pilot.press(k)
            await pilot.pause()
        return app.results
    return asyncio.run(go())


def test_enter_with_text_sends():
    assert run_keys("", ["h", "i", "enter"]) == [("send", "hi")]


def test_enter_on_emptied_clears():
    assert run_keys("draft", ["ctrl+a", "ctrl+k", "enter"]) == [("clear", "")]


def test_escape_returns_current_text():
    assert run_keys("abc", ["escape"]) == [("cancel", "abc")]


def test_title_and_state_hint():
    async def go():
        app = Host(AskScreen("wt"))
        async with app.run_test() as pilot:
            await pilot.pause()
            s = app.screen
            s.set_state_hint("busy", warn=True)
            await pilot.pause()
            return (
                str(s.query(".ask-title").first(Static).render()),
                str(s.query_one("#ask-state", Static).render()),
                s.query_one(Input).value,
            )
    t, h, v = asyncio.run(go())
    assert t == "Ask wt" and h == "busy" and v == ""
