from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import DataTable, Static
from textual.widgets.data_table import CellDoesNotExist, RowDoesNotExist

from cockpit.lib.cache import strip_control

# NUL-led so no ticket id can collide with it.
HEADER_KEY_PREFIX = "\x00org:"
ROW_INDENT = "  "

_TICKET_MAX = 26
_TITLE_MAX = 46
_STATE_MAX = 14
_AGE_MAX = 4

AMBIGUOUS_MARK = "?"
UNROUTABLE_MARK = "!"
_MARK_SLOT = 2
STARTED_STATE = "starting…"


def _ellipsize(text: str, limit: int) -> str:
    return text if len(text) <= limit + 1 else text[:limit] + "…"


def _age(updated_at: str, *, now: datetime | None = None) -> str:
    """'2d' / '6h' / '14m' from an ISO-8601 stamp (Z or ±hhmm); '' if unparsable."""
    if not updated_at:
        return ""
    try:
        stamp = datetime.fromisoformat(updated_at.strip().replace("Z", "+00:00"))
    except ValueError:
        return ""
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    minutes = int(((now or datetime.now(UTC)) - stamp).total_seconds() // 60)
    if minutes < 0:
        return ""
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


def ticket_source(ticket: dict) -> str:
    return str(ticket.get("url") or "") or str(ticket.get("id") or "")


class TicketsScreen(ModalScreen[None]):
    class Start(Message):
        def __init__(self, source: str) -> None:
            super().__init__()
            self.source = source

    class Check(Message):
        """bucket "" means every configured bucket."""

        def __init__(self, bucket: str) -> None:
            super().__init__()
            self.bucket = bucket

    DEFAULT_CSS = """
    TicketsScreen { align: center middle; }
    TicketsScreen > Vertical {
        width: 90%; max-width: 110; height: 80%;
        border: round $accent; background: $surface; padding: 1 2;
    }
    TicketsScreen .tk-title { text-style: bold; color: $accent; }
    TicketsScreen .tk-hint { color: $text-muted; }
    TicketsScreen DataTable { height: 1fr; margin-top: 1; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape,q", "cancel", "Close"),
        Binding("t", "open_ticket", "Open in browser"),
        Binding("c", "check_org", "Check this org"),
    ]

    def __init__(
        self,
        buckets: dict[str, list[dict]] | None = None,
        routes: dict[str, list[str]] | None = None,
    ) -> None:
        super().__init__()
        self._buckets = {k: list(v) for k, v in (buckets or {}).items()}
        # Stage-one candidate repos per ticket id; absent id means routing doesn't apply.
        self._routes = dict(routes or {})
        self._by_key: dict[str, dict] = {}
        self._started: set[str] = set()
        # Orgs start folded unless there is only one.
        self._open: set[str] = set(self._buckets) if len(self._buckets) == 1 else set()

    def compose(self) -> ComposeResult:
        count = sum(len(v) for v in self._buckets.values())
        with Vertical():
            yield Static("Tickets", classes="tk-title")
            yield Static(
                f"{count} assigned to you, with no worktree yet"
                if count
                else "Nothing assigned to you that doesn't already have a worktree.",
                classes="tk-hint",
                id="tk-subtitle",
            )
            yield DataTable(id="tk-table", cursor_type="row", zebra_stripes=False)
            yield Static(
                "enter opens an org, or starts the highlighted ticket · "
                "t opens it in the browser · c checks this org's tracker "
                "setup · esc to close",
                classes="tk-hint",
            )
            if legend := self._legend():
                yield Static(legend, classes="tk-hint", id="tk-legend")

    def _legend(self) -> str:
        marks = {self._marker(tid).strip() for tid in self._routes}
        parts = []
        if AMBIGUOUS_MARK in marks:
            parts.append(f"{AMBIGUOUS_MARK} several repos claim it — enter picks one")
        if UNROUTABLE_MARK in marks:
            parts.append(f"{UNROUTABLE_MARK} no configured repo routes it")
        return " · ".join(parts)

    def on_mount(self) -> None:
        table = self.query_one("#tk-table", DataTable)
        # Explicit widths: auto columns resize on idle while the cell cache keeps the old width.
        for label, cap in (
            ("Ticket", _TICKET_MAX),
            ("Title", _TITLE_MAX),
            ("State", _STATE_MAX),
            ("Age", _AGE_MAX),
        ):
            table.add_column(label, width=cap + 1, key=label)
        self._rebuild()
        table.focus()

    def _rebuild(self, *, cursor_key: str | None = None) -> None:
        table = self.query_one("#tk-table", DataTable)
        table.clear()
        self._by_key.clear()
        for bucket, tickets in self._buckets.items():
            count = f" ({len(tickets)})"
            name = _ellipsize(strip_control(bucket), _TICKET_MAX - 2 - len(count))
            table.add_row(
                Text(
                    f"{'▾' if bucket in self._open else '▸'} {name}{count}",
                    style="bold",
                ),
                Text(""),
                Text(""),
                Text(""),
                key=f"{HEADER_KEY_PREFIX}{bucket}",
            )
            if bucket in self._open:
                for ticket in tickets:
                    self._add_ticket(table, bucket, ticket)
        if cursor_key is not None:
            with contextlib.suppress(CellDoesNotExist, RowDoesNotExist, KeyError):
                table.move_cursor(row=table.get_row_index(cursor_key))

    def _marker(self, tid: str) -> str:
        names = self._routes.get(tid)
        mark = (
            ""
            if names is None
            else UNROUTABLE_MARK
            if not names
            else AMBIGUOUS_MARK
            if len(names) > 1
            else ""
        )
        return mark.ljust(_MARK_SLOT)

    def _add_ticket(self, table: DataTable, bucket: str, ticket: dict) -> None:
        tid = strip_control(str(ticket.get("id") or ""))
        if not tid:
            return
        key = (
            f"{bucket}\x00{tid}"  # bucket-qualified: one ticket may sit under two orgs
        )
        self._by_key[key] = ticket
        handle = strip_control(str(ticket.get("handle") or "")) or tid
        mark = self._marker(tid)
        room = _TICKET_MAX - len(ROW_INDENT) - len(mark)
        state = (
            STARTED_STATE
            if ticket_source(ticket) in self._started
            else _ellipsize(strip_control(str(ticket.get("state") or "")), _STATE_MAX)
        )
        table.add_row(
            Text(f"{ROW_INDENT}{mark}{_ellipsize(handle, room)}"),
            Text(_ellipsize(strip_control(str(ticket.get("title") or "")), _TITLE_MAX)),
            Text(state, style="grey62"),
            Text(_age(str(ticket.get("updated_at") or "")), style="grey62"),
            key=key,
        )

    def _cursor_key(self) -> str | None:
        table = self.query_one("#tk-table", DataTable)
        if not table.row_count:
            return None
        try:
            key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        except (CellDoesNotExist, IndexError):
            return None
        return str(key) if key else None

    def _cursor_bucket(self) -> str:
        key = self._cursor_key() or ""
        if key.startswith(HEADER_KEY_PREFIX):
            return key.removeprefix(HEADER_KEY_PREFIX)
        return key.split("\x00")[0] if "\x00" in key else ""

    def _selected(self) -> dict | None:
        key = self._cursor_key()
        return self._by_key.get(key) if key else None

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        key = self._cursor_key() or ""
        if key.startswith(HEADER_KEY_PREFIX):
            self._open ^= {key.removeprefix(HEADER_KEY_PREFIX)}
            self._rebuild(cursor_key=key)
            return
        ticket = self._selected()
        if ticket is None:
            return
        source = ticket_source(ticket)
        if not source or source in self._started:  # a double enter would spawn twice
            return
        self._started.add(source)
        self._rebuild(cursor_key=key)
        self.post_message(self.Start(source))

    def release(self, source: str) -> None:
        if source in self._started:
            self._started.discard(source)
            self._rebuild(cursor_key=self._cursor_key())

    def action_check_org(self) -> None:
        self.post_message(self.Check(self._cursor_bucket()))

    def action_open_ticket(self) -> None:
        if url := str((self._selected() or {}).get("url") or ""):
            self.app.open_url(url)

    def action_cancel(self) -> None:
        self.dismiss(None)
