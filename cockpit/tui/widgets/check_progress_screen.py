from __future__ import annotations

from contextlib import suppress
from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import LoadingIndicator, Static


class CheckProgressScreen(ModalScreen[None]):
    """The running check polls `cancelled` at repo boundaries; the thread worker can't be interrupted."""

    DEFAULT_CSS = """
    CheckProgressScreen { align: center middle; }
    CheckProgressScreen > Vertical {
        width: 60%;
        max-width: 80;
        height: auto;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    CheckProgressScreen .check-title { text-style: bold; color: $accent; }
    CheckProgressScreen LoadingIndicator { height: 1; background: $surface; }
    CheckProgressScreen .check-status { color: $text-muted; }
    CheckProgressScreen .check-hint { color: $text-muted; margin-top: 1; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,q", "cancel", "Cancel")]

    def __init__(self, title: str) -> None:
        super().__init__()
        self._title = title
        self._status = "starting…"
        self.cancelled = False

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self._title, classes="check-title")
            yield LoadingIndicator()
            yield Static(self._status, classes="check-status", id="check-status")
            yield Static("esc / q to cancel", classes="check-hint")

    def set_status(self, text: str) -> None:
        self._status = text  # may arrive before mount; compose reads it
        with suppress(NoMatches):
            self.query_one("#check-status", Static).update(text)

    def action_cancel(self) -> None:
        self.cancelled = True
        self.dismiss()
