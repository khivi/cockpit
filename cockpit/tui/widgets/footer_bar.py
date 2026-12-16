from __future__ import annotations

from collections.abc import Iterable
from typing import ClassVar

from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Static

from cockpit.tui.widgets.worktree_table import (
    EXPANDED_CAP,
    FOLD_CAP,
    HEADER_CAP,
    HIDDEN_CAP,
    PARKED_CAP,
    SNOOZED_CAP,
)


class FooterBar(Horizontal):
    """Row keys left, global keys right, derived from the app's BINDINGS triples."""

    DEFAULT_CSS = """
    FooterBar {
        height: 1;
        dock: bottom;
        background: $panel;
    }
    FooterBar > #footer-row {
        width: 1fr;
        color: $accent;
        content-align: left middle;
        padding-left: 1;
    }
    FooterBar > #footer-global {
        width: auto;
        color: $text-muted;
        content-align: right middle;
        padding-right: 1;
    }
    """

    ROW_ACTIONS = frozenset(
        {
            "focus_row",
            "open_pr",
            "open_ticket",
            "close_row",
            "force_close_row",
            "mute_row",
            "snooze_row",
            "ask_row",
            "ask_snoozed",
        }
    )

    # Capability token a row must carry for the key to be advertised; unknown caps gate nothing.
    ACTION_REQUIRES: ClassVar[dict[str, str]] = {
        "open_pr": "pr",
        "mute_row": "pr",
        "snooze_row": "pr",
        "open_ticket": "ticket",
        "ask_row": "workspace",
    }

    GLOBAL_ORDER = ("hide_repo", "new_workspace", "ticket_inbox", "brief", "sync", "quit")

    LABELS: ClassVar[dict[str, str]] = {
        "focus_row": "Focus",
        "open_pr": "PR",
        "open_ticket": "Ticket",
        "close_row": "Close",
        "force_close_row": "Force",
        "mute_row": "Mute",
        "snooze_row": "Snooze",
        "ask_row": "Ask",
        "ask_snoozed": "Ask snoozed",
        "new_workspace": "New",
        "ticket_inbox": "Tickets",
        "spawn_failures": "Failed",
        "brief": "Day",
        "hide_repo": "Hide",
        "sync": "Sync",
        "quit": "Quit",
    }

    _CLOSE_TOOLTIP = (
        "c closes the workspace and removes the worktree; C additionally "
        "overrides the refusal on a PR that is still open.\n"
        "Neither ever discards uncommitted changes or unlanded commits — those "
        "refuse both ways, naming what is in the way."
    )

    TOOLTIPS: ClassVar[dict[str, str]] = {
        "focus_row": (
            "Go to this row's workspace, spawning one first if it doesn't have "
            "one yet."
        ),
        "open_pr": "Open this row's pull request on GitHub in your browser.",
        "open_ticket": (
            "Open the ticket this PR delivers — Linear, Jira, GitHub issue or "
            "Trello card, whichever the repo tracks — in your browser."
        ),
        "ask_row": (
            "Send one line to this row's Claude session. A session that is "
            "mid-turn or waiting on a permission prompt refuses it, and your "
            "text is kept.\n"
            "On a repo header it goes to every session in that repo."
        ),
        "ask_snoozed": (
            "Send one line to every session in this repo's snoozed section, "
            "without expanding it first.\n"
            "Snoozing silences the automatic nudge, never a message you type — "
            "and the rows stay snoozed afterwards."
        ),
        "close_row": _CLOSE_TOOLTIP,
        "force_close_row": _CLOSE_TOOLTIP,
        "mute_row": (
            "Stop nudging me about this PR, indefinitely. Press again to unmute."
        ),
        "snooze_row": (
            "Not my turn: fold this PR into the repo's snoozed section and go "
            "quiet.\n"
            "It wakes itself on review activity or on new trouble like CI going "
            "red — there is no timer."
        ),
        "hide_repo": (
            "Park this repo: it stops polling GitHub, its rows fold into "
            "'▸ N repos hidden', and its idle workspaces close.\n"
            "Nothing is torn down — no worktree removed, no branch deleted."
        ),
        "new_workspace": (
            "Start new work. A branch name, PR number, ticket id, or Slack link "
            "becomes a worktree with a workspace on it."
        ),
        "ticket_inbox": (
            "Tickets assigned to you that have no worktree yet, grouped by org.\n"
            "Enter on one starts it: a worktree, a workspace and a session, the "
            "same as typing its id into New.\n"
            "c in there checks an org's tracker setup — credentials, connection, "
            "team or board names, declared MCP server."
        ),
        "spawn_failures": (
            "PRs whose background worktree spawn failed, with the error. Such a "
            "PR has no worktree and so no row.\n"
            "The header shows a count whenever there are any."
        ),
        "brief": (
            "Where to start today, then what changed since yesterday: PRs, "
            "commits on each repo's default branch, Claude sessions and tickets."
        ),
        "sync": (
            "Reconcile every repo now instead of waiting for the tick — the "
            "same full cycle the timer runs, never scoped to one repo."
        ),
        "quit": "Quit the dashboard. The reconcile daemon stops with it.",
    }

    # Row actions that stay advertised on a repo header / on a `▸ N snoozed` fold row.
    HEADER_ROW_ACTIONS = frozenset({"ask_row", "ask_snoozed"})
    SNOOZED_ROW_ACTIONS = frozenset({"snooze_row", "ask_snoozed"})

    HIDDEN_ACTIONS = frozenset({"dismiss_overlay", "spawn_failures"})

    # Backends ("cmux" | "limux" | "none") on which a row action works at all.
    BACKEND_ACTIONS: ClassVar[dict[str, frozenset[str]]] = {
        "focus_row": frozenset({"cmux", "limux"}),
        "ask_row": frozenset({"cmux"}),
        "ask_snoozed": frozenset({"cmux"}),
    }

    def __init__(
        self,
        bindings: Iterable[object],
        *,
        show_tickets: bool = True,
        backend: str,
        **kwargs: object,
    ) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._hints: list[tuple[str, str, str]] = [
            (str(b[0]), str(b[1]), str(b[2]))
            for b in bindings
            if isinstance(b, tuple) and len(b) >= 3
        ]
        self._show_tickets = show_tickets
        self._backend = backend
        self._row_caps: frozenset[str] | None = None
        self.row_text = ""
        self.global_text = ""

    def _label(self, action: str, desc: str) -> str:
        caps = self._row_caps or frozenset()
        if action == "mute_row" and "muted" in caps:
            return "Unmute"
        if action == "snooze_row":
            if SNOOZED_CAP in caps:
                return "Collapse" if EXPANDED_CAP in caps else "Expand"
            if "snoozed" in caps:
                return "Wake"
        if action == "ask_row" and HEADER_CAP in caps and HIDDEN_CAP not in caps:
            return "Ask repo"
        if action == "hide_repo":
            if HIDDEN_CAP in caps:
                return "Collapse" if EXPANDED_CAP in caps else "Reveal"
            if PARKED_CAP in caps:
                return "Unhide"
        return self.LABELS.get(action) or (desc.split()[0] if desc else action)

    def _seg(self, key: str, action: str, desc: str) -> str:
        # The link wraps the label too: on_mouse_move reads its @click meta to find a tooltip.
        return f"[@click=app.{action}][b]{key}[/b] {self._label(action, desc)}[/]"

    def _close_seg(self, close_key: str, force_key: str | None) -> str:
        close_link = f"[@click=app.close_row][b]{close_key}[/b][/]"
        label = f"[@click=app.close_row]{self._label('close_row', 'Close')}[/]"
        if force_key is None:
            return f"{close_link} {label}"
        return f"{close_link}/[@click=app.force_close_row][b]{force_key}[/b][/] {label}"

    def compose(self) -> ComposeResult:
        yield Static("", id="footer-row")
        yield Static("", id="footer-global")

    def on_mount(self) -> None:
        self._rebuild()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        action = str(event.style.meta.get("@click", "")).removeprefix("app.")
        tooltip = self.TOOLTIPS.get(action)
        if tooltip != self.tooltip:
            self.tooltip = tooltip

    def set_row_state(self, caps: frozenset[str] | None) -> None:
        if caps != self._row_caps:
            self._row_caps = caps
            if self.is_mounted:
                self._rebuild()

    def _skip(self, action: str) -> bool:
        caps = self._row_caps
        known = caps or frozenset()
        is_row = action in self.ROW_ACTIONS
        if action in self.HIDDEN_ACTIONS:
            return True
        # Unlike other row keys, `A` needs a known fold: it names a section that may not exist.
        if action == "ask_snoozed" and FOLD_CAP not in known:
            return True
        on_fold_row = caps is not None and SNOOZED_CAP in caps
        if is_row and on_fold_row and action not in self.SNOOZED_ROW_ACTIONS:
            return True
        on_header = caps is not None and HEADER_CAP in caps
        # The `▸ N repos hidden` row carries HEADER_CAP but names no repo.
        on_repo_row = on_header and HIDDEN_CAP not in known
        if is_row and on_header and not (on_repo_row and action in self.HEADER_ROW_ACTIONS):
            return True
        if action == "hide_repo" and caps is not None and HEADER_CAP not in caps:
            return True
        if action in ("open_ticket", "ticket_inbox") and not self._show_tickets:
            return True
        allowed = self.BACKEND_ACTIONS.get(action)
        if allowed is not None and self._backend not in allowed:
            return True
        # A primary checkout without a workspace has nothing for c/C to close.
        if (
            action in ("close_row", "force_close_row")
            and "primary" in known
            and "workspace" not in known
            and caps is not None
        ):
            return True
        if caps is not None:
            req = self.ACTION_REQUIRES.get(action)
            if (on_repo_row and action in self.HEADER_ROW_ACTIONS) or (
                on_fold_row and action in self.SNOOZED_ROW_ACTIONS
            ):
                req = None
            if req is not None and req not in caps:
                return True
        return False

    def _rebuild(self) -> None:
        left: list[str] = []
        right: list[tuple[int, int, str]] = []
        key_by_action = {action: key for key, action, _ in self._hints}
        for key, action, desc in self._hints:
            if self._skip(action) or action == "force_close_row":
                continue
            if action == "close_row":
                seg = self._close_seg(key, key_by_action.get("force_close_row"))
            else:
                seg = self._seg(key, action, desc)
            if action in self.ROW_ACTIONS:
                left.append(seg)
            else:
                order = (
                    self.GLOBAL_ORDER.index(action)
                    if action in self.GLOBAL_ORDER
                    else len(self.GLOBAL_ORDER)
                )
                right.append((order, len(right), seg))
        self.row_text = "   ".join(left)
        self.global_text = "   ".join(seg for _, _, seg in sorted(right))
        self.query_one("#footer-row", Static).update(self.row_text)
        self.query_one("#footer-global", Static).update(self.global_text)
