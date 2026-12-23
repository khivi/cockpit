from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from cockpit.lib.cache import strip_control_keep_sgr


class ConfigScreen(ModalScreen[None]):
    DEFAULT_CSS = """
    ConfigScreen { align: center middle; }
    ConfigScreen > VerticalScroll {
        width: 80%; max-width: 110; height: 80%;
        border: round $accent; background: $surface; padding: 1 2;
    }
    ConfigScreen .config-title { text-style: bold; color: $accent; margin-bottom: 1; }
    ConfigScreen .config-hint { color: $text-muted; margin-top: 1; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,q", "dismiss", "Close")]

    def __init__(self, title: str, body: str) -> None:
        super().__init__()
        self._title = title
        self._body = body

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(self._title, classes="config-title")
            # from_ansi, not markup: bodies hold ANSI colours and literal brackets.
            yield Static(Text.from_ansi(strip_control_keep_sgr(self._body)))
            yield Static("esc / q to close", classes="config-hint")


class ConfigCommands(Provider):
    # Order is the empty-palette menu order.
    COMMANDS = (
        (
            "Day (d): where to start, what changed since yesterday",
            "action_brief",
            "What needs you, then PRs, commits, sessions and tickets since yesterday",
        ),
        (
            "Output: recent tick log",
            "action_show_output",
            "Show the captured slow / fast tick output",
        ),
        (
            "Show config: all repos",
            "action_show_full_config",
            "Show the full cockpit config (all repos + globals)",
        ),
        (
            "Spawn failures: background spawns that failed",
            "action_spawn_failures",
            "Show PRs whose background worktree spawn failed, and why",
        ),
        (
            "Edit config: open in $EDITOR",
            "action_edit_config",
            "Edit config.json in $EDITOR (changes apply on restart)",
        ),
        (
            "What's new: release notes in browser",
            "action_open_release_notes",
            "Open the releases page — what changed since you upgraded",
        ),
        (
            "Feature guide: open in browser",
            "action_open_feature_guide",
            "Open FEATURES.md — the full tour of what cockpit does",
        ),
    )

    def _runner(self, action: str) -> Callable[[], None]:
        app = self.app
        return lambda: getattr(app, action)()

    async def discover(self) -> Hits:
        for label, action, help_text in self.COMMANDS:
            yield DiscoveryHit(label, self._runner(action), text=label, help=help_text)

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for label, action, help_text in self.COMMANDS:
            score = matcher.match(label)
            if score > 0:
                yield Hit(
                    score,
                    matcher.highlight(label),
                    self._runner(action),
                    help=help_text,
                )
