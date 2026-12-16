from __future__ import annotations

from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Select, Static


class RepoPickScreen(ModalScreen["str | None"]):
    """Dismisses with a repo name, or None."""

    DEFAULT_CSS = """
    RepoPickScreen { align: center middle; }
    RepoPickScreen > Vertical {
        width: 80%;
        max-width: 70;
        height: auto;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    RepoPickScreen .rp-title { text-style: bold; color: $accent; }
    RepoPickScreen .rp-hint { color: $text-muted; }
    RepoPickScreen Select { margin: 1 0; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, ref: str, repos: list[str]) -> None:
        super().__init__()
        self._ref = ref
        self._repos = list(repos)

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(self._ref, classes="rp-title")
            yield Static(
                f"{len(self._repos)} repos claim this ticket. Which one?", classes="rp-hint"
            )
            # Blank start: a preselected Select would post Changed on mount and dismiss at once.
            yield Select([(n, n) for n in self._repos], allow_blank=True, id="rp-select")
            yield Static("enter to start · esc to cancel", classes="rp-hint")

    def on_mount(self) -> None:
        self.query_one("#rp-select", Select).focus()

    def on_select_changed(self, event: Select.Changed) -> None:
        # Select.NULL, not BLANK: BLANK is plain False in Textual 8.
        if event.value is not Select.NULL:
            self.dismiss(str(event.value))

    def action_cancel(self) -> None:
        self.dismiss(None)
