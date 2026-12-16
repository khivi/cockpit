from __future__ import annotations

from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, Select, Static


class NewWorkspaceScreen(ModalScreen["tuple[str, str | None] | None"]):
    """Dismisses with (source, repo_path), or None for blank input / escape.

    repos is [(display_name, expanded_path)]. use_worktree:false repos (no_worktree_paths)
    prefill the repo name and, once busy, reject a second workspace.
    """

    DEFAULT_CSS = """
    NewWorkspaceScreen { align: center middle; }
    NewWorkspaceScreen > VerticalScroll {
        width: 80%;
        max-width: 90;
        height: auto;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    NewWorkspaceScreen .nw-title { text-style: bold; color: $accent; margin-bottom: 1; }
    NewWorkspaceScreen .nw-hint { color: $text-muted; }
    NewWorkspaceScreen Input { margin: 1 0; }
    NewWorkspaceScreen Select { margin: 1 0; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    BUSY_SUFFIX = "  (open — use f)"
    HIDDEN_SUFFIX = "  (hidden)"

    def __init__(
        self,
        repos: list[tuple[str, str]] | None = None,
        default_path: str | None = None,
        *,
        no_worktree_paths: set[str] | None = None,
        busy_paths: set[str] | None = None,
        hidden_paths: set[str] | None = None,
    ) -> None:
        super().__init__()
        self._hidden = set(hidden_paths or ())
        self._repos = sorted(repos or [], key=lambda repo: repo[1] in self._hidden)  # stable
        self._default_path = default_path
        self._has_select = len(self._repos) > 1
        self._no_worktree = set(no_worktree_paths or ())
        self._busy = set(busy_paths or ())
        self._name_by_path = {path: name for name, path in self._repos}

    def _default_name(self, path: str | None) -> str:
        if path is not None and path in self._no_worktree:
            return self._name_by_path.get(path, "")
        return ""

    def _option_label(self, name: str, path: str) -> str:
        if path in self._hidden:
            name += self.HIDDEN_SUFFIX
        return f"{name}{self.BUSY_SUFFIX}" if path in self._busy else name

    def _option_prompt(self, name: str, path: str) -> str | Text:
        label = self._option_label(name, path)
        return Text(label, style="dim") if path in self._hidden else label

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static("New workspace", classes="nw-title")
            yield Static(
                "Branch name, PR (#N or URL), Linear id, or Slack thread URL", classes="nw-hint"
            )
            if self._has_select:
                paths = {p for _n, p in self._repos}
                value = self._default_path if self._default_path in paths else self._repos[0][1]
                yield Select(
                    [(self._option_prompt(n, p), p) for n, p in self._repos],
                    value=value,
                    allow_blank=False,
                    id="nw-repo",
                )
            elif self._repos:
                yield Static(f"  (repo: {self._option_label(*self._repos[0])})", classes="nw-hint")
            yield Input(placeholder="fix-login  |  #1234  |  PE-1234", id="nw-input")
            yield Static("", id="nw-error", classes="nw-hint")
            yield Static("enter to create · esc to cancel", classes="nw-hint")

    def on_mount(self) -> None:
        inp = self.query_one("#nw-input", Input)
        inp.focus()
        inp.value = self._default_name(self._selected_repo_path())

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id != "nw-repo":
            return
        path = None if event.value is Select.BLANK else str(event.value)
        default = self._default_name(path)
        if default:  # never clobber a typed branch when switching to a worktree repo
            self.query_one("#nw-input", Input).value = default
        self.query_one("#nw-error", Static).update("")

    def _selected_repo_path(self) -> str | None:
        if self._has_select:
            value = self.query_one("#nw-repo", Select).value
            if value is not Select.BLANK and value is not None:
                return str(value)
        return self._repos[0][1] if self._repos else None

    def on_input_submitted(self, event: Input.Submitted) -> None:
        source = event.value.strip()
        if not source:
            self.dismiss(None)
            return
        path = self._selected_repo_path()
        if path in self._busy:
            name = self._name_by_path.get(path, path)
            self.query_one("#nw-error", Static).update(
                f"[b]{name}[/b] already has a workspace — press f to focus it"
            )
            return
        self.dismiss((source, path))

    def action_cancel(self) -> None:
        self.dismiss(None)
