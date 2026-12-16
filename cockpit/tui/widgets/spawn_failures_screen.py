from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Static

from cockpit.lib.cache import strip_control
from cockpit.tui.widgets.tickets_screen import _age, _ellipsize

# (label, max chars); columns get explicit width cap+1 so auto-sizing can't fight the render cache.
_COLS = (("PR", 6), ("Repo", 22), ("Title", 28), ("Fails", 5), ("Age", 4), ("Error", 40))


class SpawnFailuresScreen(ModalScreen[None]):
    DEFAULT_CSS = """
    SpawnFailuresScreen { align: center middle; }
    SpawnFailuresScreen > Vertical {
        width: 95%;
        max-width: 140;
        height: 60%;
        border: round $accent;
        background: $surface;
        padding: 1 2;
    }
    SpawnFailuresScreen .sf-title { text-style: bold; color: $accent; }
    SpawnFailuresScreen .sf-hint { color: $text-muted; }
    SpawnFailuresScreen DataTable { height: 1fr; margin-top: 1; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,q", "cancel", "Close")]

    def __init__(self, failures: list[dict] | None = None) -> None:
        super().__init__()
        self._failures = sorted(failures or [], key=lambda f: f.get("ts") or 0, reverse=True)
        self._errors: dict[str, str] = {}

    def compose(self) -> ComposeResult:
        n = len(self._failures)
        sub = (
            f"{n} background spawn{'s' if n != 1 else ''} failed, with no worktree"
            if n
            else "No background spawn has failed."
        )
        with Vertical():
            yield Static("Failed spawns", classes="sf-title")
            yield Static(sub, classes="sf-hint")
            yield DataTable(id="sf-table", cursor_type="row", zebra_stripes=False)
            yield Static(
                "The daemon retries on its own; a row clears once the PR has a "
                "worktree or is no longer open · hover the error for its full "
                "text · esc to close",
                classes="sf-hint",
            )

    def on_mount(self) -> None:
        table = self.query_one("#sf-table", DataTable)
        for label, cap in _COLS:
            table.add_column(label, width=cap + 1, key=label)
        for i, f in enumerate(self._failures):
            key = str(i)
            error = self._errors[key] = strip_control(str(f.get("error") or ""))
            ts = f.get("ts")
            age = (
                _age(datetime.fromtimestamp(float(ts), UTC).isoformat())
                if isinstance(ts, int | float)
                else ""
            )
            cells = (
                f"#{f.get('pr', '')}",
                strip_control(str(f.get("repo") or "")),
                strip_control(str(f.get("title") or "")),
                str(f.get("failures") or ""),
            )
            table.add_row(
                *(Text(_ellipsize(c, cap)) for c, (_l, cap) in zip(cells, _COLS)),
                Text(age, style="grey62"),
                Text(_ellipsize(error, _COLS[5][1]), style="red"),
                key=key,
            )
        self._sync_tooltip(table)
        table.focus()

    def _sync_tooltip(self, table: DataTable) -> None:
        key = None
        if table.row_count:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        table.tooltip = self._errors.get(str(key), "") or None

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self._sync_tooltip(event.data_table)

    def action_cancel(self) -> None:
        self.dismiss(None)
