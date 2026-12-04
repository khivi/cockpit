"""Headless tests for the ConfigScreen modal (cockpit/tui/widgets/config_screen.py).

The body is rendered with `Text.from_ansi`, NOT a raw markup string — the
captured tick output carries ANSI colour codes and bare brackets (`[clean]`,
`[2026-…]`) and JSON config bodies carry `[` `]` array delimiters, all of which
Textual's markup parser mangles into garbled cream-highlighted boxes. These
tests pin that the body Static gets a parsed `Text` so brackets survive verbatim
and the only styling is the decoded foreground colour (no background fill).
"""

from __future__ import annotations

from typing import Any

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.command import DiscoveryHit
from textual.screen import Screen
from textual.widgets import Static

from cockpit.tui.widgets.config_screen import ConfigCommands, ConfigScreen

pytestmark = pytest.mark.asyncio


class _Host(App[None]):
    def compose(self) -> ComposeResult:
        yield Static("host", id="host")


def _body_content(screen: Screen[object]) -> Any:
    # The middle Static (title, body, hint) holds the rendered body. Read the
    # stored content object: a `Text` (our fix) vs a raw `str` (markup-parsed).
    # `app.screen` is typed `Screen[object]`; the body content is dynamically a
    # `Text` or `str`, so the return is `Any` (callers assert the concrete type).
    body = screen.query(Static)[1]
    return body._Static__content  # type: ignore[attr-defined]


async def test_body_renders_as_text_not_markup_string():
    # A raw string would run through Textual's markup parser; a Text renderable
    # bypasses it.
    app = _Host()
    async with app.run_test() as pilot:
        await app.push_screen(ConfigScreen("t", "[clean] plain body"))
        await pilot.pause()
        assert isinstance(_body_content(app.screen), Text)


async def test_brackets_survive_verbatim():
    # `[clean]` must render literally — markup parsing would consume it as a tag.
    app = _Host()
    async with app.run_test() as pilot:
        await app.push_screen(ConfigScreen("t", "refreshed #1 -> tui  [clean]"))
        await pilot.pause()
        assert "[clean]" in _body_content(app.screen).plain


async def test_ansi_decoded_to_foreground_only():
    # An ANSI green span decodes to a foreground style with NO background fill —
    # the cream box bug was a background leaking onto styled segments.
    app = _Host()
    body = "\x1b[32m[2026-06-08]\x1b[0m ok"
    async with app.run_test() as pilot:
        await app.push_screen(ConfigScreen("t", body))
        await pilot.pause()
        text = _body_content(app.screen)
        assert text.plain == "[2026-06-08] ok"
        styled = [s for s in text.spans if s.style]
        assert styled, "expected the ANSI colour to produce a styled span"
        for span in styled:
            assert span.style.bgcolor is None


async def test_palette_offers_edit_config():
    # The Ctrl+P palette must list the edit entry alongside the read entries.
    app = _Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        provider = ConfigCommands(app.screen)
        hits = [h async for h in provider.search("edit config")]
        assert any("Edit config" in str(h.text) for h in hits)


async def test_plain_json_body_is_unstyled():
    # A JSON config body (no ANSI) yields plain text with no spans — and its `[`
    # `]` array delimiters are not consumed as markup.
    app = _Host()
    async with app.run_test() as pilot:
        await app.push_screen(ConfigScreen("t", '{"repos": ["a", "b"]}'))
        await pilot.pause()
        text = _body_content(app.screen)
        assert text.plain == '{"repos": ["a", "b"]}'
        assert text.spans == []


@pytest.mark.covers("globalkeys.sync~1")
async def test_palette_offers_output_but_not_sync():
    # Output is palette-only, so its hit is the ONLY in-app route to it. Sync
    # has the `s` key instead — one surface per action, or the two drift.
    app = _Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        provider = ConfigCommands(app.screen)
        output = [h async for h in provider.search("output")]
        assert any("Output" in str(h.text) for h in output)
        assert not any(
            "Sync" in str(h.text) for h in [x async for x in provider.search("sync")]
        )


async def test_palette_offers_the_feature_guide():
    # The guide is palette-only (no key), so the palette entry is its ONLY
    # in-app route — a missing hit means the feature is unreachable.
    app = _Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        provider = ConfigCommands(app.screen)
        hits = [h async for h in provider.search("feature guide")]
        assert any("Feature guide" in str(h.text) for h in hits)


async def test_palette_offers_the_release_notes():
    # Same as the guide: palette-only, so the entry is the only in-app route to
    # what an upgrade changed. Searched by the words a user would actually type.
    app = _Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        provider = ConfigCommands(app.screen)
        for query in ("what's new", "release notes"):
            hits = [h async for h in provider.search(query)]
            assert any("What's new" in str(h.text) for h in hits), query


@pytest.mark.covers("palette.discover~1")
async def test_every_entry_shows_on_an_empty_palette():
    # `discover` is what fills the palette before anything is typed; `search`
    # runs only once there IS a query. Implementing search alone left `^P`
    # showing Textual's system commands and none of cockpit's, so every entry —
    # none of which has a key — was reachable only by typing a label you'd have
    # to already know. Testing search alone is what let that ship, so this
    # asserts the empty-palette path directly.
    app = _Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        provider = ConfigCommands(app.screen)
        labels = []
        async for hit in provider.discover():
            # A plain `Hit` here would score-sort into the typed-query list
            # instead of showing on the empty palette, so the type is the
            # assertion — and it narrows the union for `.display`.
            assert isinstance(hit, DiscoveryHit)
            labels.append(str(hit.display))
        assert labels == [label for label, _, _ in ConfigCommands.COMMANDS]


async def test_discovered_entries_invoke_their_app_action():
    # A DiscoveryHit carries the callback the palette fires on selection; a
    # late-bound closure over the loop variable would make every entry run the
    # last action.
    called: list[str] = []

    class _Recorder(_Host):
        def action_brief(self) -> None:
            called.append("brief")

        def action_show_output(self) -> None:
            called.append("output")

        def action_show_full_config(self) -> None:
            called.append("show")

        def action_spawn_failures(self) -> None:
            called.append("failures")

        def action_edit_config(self) -> None:
            called.append("edit")

        def action_open_feature_guide(self) -> None:
            called.append("guide")

        def action_open_release_notes(self) -> None:
            called.append("news")

    app = _Recorder()
    async with app.run_test() as pilot:
        await pilot.pause()
        provider = ConfigCommands(app.screen)
        async for hit in provider.discover():
            hit.command()
    assert called == ["brief", "output", "show", "failures", "edit", "news", "guide"]


@pytest.mark.covers("palette.order~1")
async def test_palette_order_runs_in_app_before_it_leaves():
    # `discover` yields in COMMANDS order, so the tuple IS the empty palette.
    # Ordered by distance from the dashboard: overlays, then $EDITOR, then the
    # browser pair. Appending a new entry to the end would silently break that.
    app = _Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        provider = ConfigCommands(app.screen)
        labels = []
        async for hit in provider.discover():
            # Narrows `DiscoveryHit | Hit` for `.display`, as above.
            assert isinstance(hit, DiscoveryHit)
            labels.append(str(hit.display))
    in_app = [
        i for i, x in enumerate(labels) if "browser" not in x and "$EDITOR" not in x
    ]
    editor = [i for i, x in enumerate(labels) if "$EDITOR" in x]
    browser = [i for i, x in enumerate(labels) if "browser" in x]
    assert max(in_app) < min(editor) < min(browser)
    # Recent before reference, inside the browser pair.
    assert labels.index("What's new: release notes in browser") < labels.index(
        "Feature guide: open in browser"
    )


@pytest.mark.covers("tui.output-escapes~1")
async def test_body_keeps_colour_but_drops_an_osc8_link():
    """Tick output interpolates a session-settable workspace name; its OSC 8
    link must not become a live hyperlink in the overlay."""
    app = _Host()
    body = "\x1b[32mok\x1b[0m ws=\x1b]8;;file:///etc/passwd\x1b\\x\x1b]8;;\x1b\\"
    async with app.run_test() as pilot:
        await app.push_screen(ConfigScreen("t", body))
        await pilot.pause()
        text = _body_content(app.screen)
        assert not any(getattr(sp.style, "link", None) for sp in text.spans if sp.style)
        assert "file:///etc/passwd" in text.plain  # visible, not clickable
        assert any(sp.style for sp in text.spans)  # the SGR colour survived
