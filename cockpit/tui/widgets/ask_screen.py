"""One-line prompt modal; an Input (never TextArea) because cmux send turns every newline into Enter."""

from __future__ import annotations

from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Static


class AskScreen(ModalScreen["tuple[str, str]"]):
    """Dismisses with (outcome, text): send / clear (blank submit) / cancel (escape, keeps typed text)."""

    DEFAULT_CSS = """
    AskScreen { align: center middle; }
    AskScreen > VerticalScroll {
        width: 80%; max-width: 90; height: auto;
        border: round $accent; background: $surface; padding: 1 2;
    }
    AskScreen .ask-title { text-style: bold; color: $accent; margin-bottom: 1; }
    AskScreen .ask-hint { color: $text-muted; }
    AskScreen Input { margin: 1 0; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, target: str = "", initial: str = "") -> None:
        super().__init__()
        self._target = target
        self._initial = initial

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(
                f"Ask {self._target}" if self._target else "Ask", classes="ask-title"
            )
            yield Static(
                "Sent to this row's Claude session as a prompt. One line — "
                "a newline would submit early.",
                classes="ask-hint",
            )
            yield Input(
                value=self._initial,
                placeholder="rebase onto main and force-push",
                id="ask-input",
            )
            yield Static("", id="ask-state", classes="ask-hint")
            yield Static("enter to send · esc to cancel", classes="ask-hint")

    def set_state_hint(self, message: str, *, warn: bool = False) -> None:
        self.query_one("#ask-state", Static).update(
            f"[b]{message}[/b]" if warn else message
        )

    def on_mount(self) -> None:
        inp = self.query_one(Input)
        inp.focus()
        if inp.value:
            inp.action_end()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        self.dismiss(("send", text) if text else ("clear", ""))

    def action_cancel(self) -> None:
        self.dismiss(("cancel", self.query_one(Input).value.strip()))
