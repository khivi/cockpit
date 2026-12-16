from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import events
from textual.binding import Binding, BindingType
from textual.content import Content
from textual.coordinate import Coordinate
from textual.message import Message
from textual.widgets import DataTable
from textual.widgets.data_table import CellDoesNotExist, RowDoesNotExist

from cockpit.lib.cache import (
    cwd_cache,
    find_pr_payload,
    read_text,
    read_worktree_cost,
    strip_control,
    ticket_display,
)
from cockpit.lib.cmux import DEVDONE_ICON
from cockpit.lib.colors import CMUX_COLOR_ANSI
from cockpit.lib.constants import MAIN_BRANCHES
from cockpit.lib.git import Worktree
from cockpit.lib.stacks import stack_order
from cockpit.lib.starship import (
    _PR_STATE_ICON,
    ICON_PR_MUTED,
    ICON_PR_NUDGE,
    ICON_STAGED,
    ICON_UNSTAGED,
    ICON_UNTRACKED,
)
from cockpit.tui.widgets.tickets_screen import _age, _ellipsize

_APPROVAL_ICON = "🔀"
_STATUS_ICON = "📍"
_DIRTY_ICON = ICON_UNSTAGED
_DIFF_COMMENT_ICON = "📝"  # local cmux diff-viewer notes, unlike 💬 (GitHub threads)
_WAIT_ICON = "✋"
_WAIT_GLYPHS: dict[str, tuple[str, str]] = {
    "permission": ("✋", "Waiting on a permission prompt"),
    "question": ("❓", "Waiting on your answer to a question"),
    "plan": ("📋", "Waiting on plan approval"),
}
_ANSWER_UNREAD = "●"
_ANSWER_READ = "○"

# Ticket state name substring -> (icon, style); first match wins, so specific names precede bare ones.
# Glyphs deliberately disjoint from the PR-state column's.
_LINEAR_STATUS_ICONS: tuple[tuple[str, str, str], ...] = (
    ("cancel", "🚫", "red"),
    ("duplicate", "🚫", "red"),
    ("dev done", DEVDONE_ICON, "green"),
    ("review", "🔍", "yellow"),
    ("progress", "🚧", "cyan"),
    ("doing", "🚧", "cyan"),
    ("ongoing", "🚧", "cyan"),
    ("started", "🚧", "cyan"),
    ("done", "🟢", "green"),
    ("complete", "🟢", "green"),
    ("ship", "🟢", "green"),
    ("deploy", "🟢", "green"),
    ("closed", "🟢", "green"),
    ("open", "🚧", "cyan"),
    ("backlog", "📋", "grey50"),
    ("triage", "🩺", "grey50"),
    ("todo", "⬜", "grey50"),
    ("to do", "⬜", "grey50"),
)
_LINEAR_STATUS_FALLBACK = ("◎", "white")


def _linear_status_icon(state: str) -> tuple[str, str]:
    low = state.lower()
    for needle, icon, style in _LINEAR_STATUS_ICONS:
        if needle in low:
            return icon, style
    return _LINEAR_STATUS_FALLBACK


# (display name, cache key/nwo, sidebar_color, tickets provider, worktrees); the cache key can
# differ from the display name when the config sets a label.
Inventory = list[tuple[str, str, str | None, str, list[Worktree]]]

# NUL-led sentinel row keys never collide with absolute worktree paths.
HEADER_KEY_PREFIX = "\x00hdr:"
HIDDEN_ROW_KEY = f"{HEADER_KEY_PREFIX}\x00hidden"
# Not nested under HEADER_KEY_PREFIX: the cursor-skip loop must not hop off a snoozed row.
SNOOZED_KEY_PREFIX = "\x00snz:"


def snoozed_row_key(repo_name: str) -> str:
    return f"{SNOOZED_KEY_PREFIX}{repo_name}"


def _is_sentinel(key: str) -> bool:
    return key.startswith("\x00")


# Capability tokens handed to the footer.
HEADER_CAP = "header"
HIDDEN_CAP = "hiddenrow"
EXPANDED_CAP = "expanded"
PARKED_CAP = "parked"
SNOOZED_CAP = "snoozedrow"
FOLD_CAP = "snoozedfold"  # repo header or fold row of a repo that has a snoozed fold

_STATE = {
    k: (_PR_STATE_ICON[k], c)
    for k, c in (
        ("APPROVED", "green"),
        ("OPEN", "cyan"),
        ("DRAFT", "grey50"),
        ("REVIEW_REQUIRED", "yellow"),
        ("CHANGES_REQUESTED", "red"),
        ("MERGED", "magenta"),
        ("CLOSED", "red"),
    )
}
_CI_STYLE = {"✓": "green", "✗": "red", "•": "yellow", "?": "grey50"}

ROW_INDENT = "   "
_STACK_INDENT = "  "
# Cells every row reserves for the status glyph (widest glyph is 2 cells + a space).
_STATUS_SLOT = 3
# Header rule width: covers a typical widest row (3+3+22+1), not a stacked one.
_RULE_WIDTH = 29
_LABEL_MAX = 22
_TICKET_MAX = 18
_BAND_SNOOZED = 2


def column_labels(*, show_tickets: bool, show_cost: bool = False) -> tuple[str, ...]:
    cols = ["Workspace", _WAIT_ICON, "PR", _DIRTY_ICON, _DIFF_COMMENT_ICON, _APPROVAL_ICON, "CI", "💬"]
    if show_tickets:
        cols += ["Ticket", _STATUS_ICON]
    cols += ["Author", "Title"]
    if show_cost:
        cols += ["$"]
    return tuple(cols)


def _full_label(wt: Worktree) -> str:
    return wt.label or wt.short


def _display_label(wt: Worktree) -> str:
    return _ellipsize(_full_label(wt), _LABEL_MAX)


def _cell(wt: Worktree, stem: str) -> str:
    return read_text(cwd_cache(stem, wt.path))


def _row_band(wt: Worktree) -> int:
    """0 my queue, 1 a coworker's PR, 2 snoozed (snooze outranks review)."""
    if _cell(wt, "pr-snoozed"):
        return _BAND_SNOOZED
    return 1 if _cell(wt, "pr-author") else 0


def _chains(wts: list[Worktree]) -> list[list[tuple[int, int]]]:
    """Stacked-PR chains as [(index into wts, depth)], tip first, banded by tip (stable)."""
    chains: list[list[tuple[int, int]]] = []
    path_of = {wt.branch: wt.path for wt in wts}
    for i, depth in stack_order(
        [wt.branch for wt in wts],
        lambda branch: read_text(cwd_cache("pr-base", path_of[branch])) if branch in path_of else "",
    ):
        if depth == 0 or not chains:
            chains.append([(i, depth)])
        else:
            chains[-1].append((i, depth))
    chains.sort(key=lambda chain: _row_band(wts[chain[0][0]]))
    return chains


def _split_snoozed(
    wts: list[Worktree],
) -> tuple[list[tuple[Worktree, int]], list[tuple[Worktree, int]]]:
    """(live rows, snoozed rows); split per chain so a stack is never torn."""
    live: list[tuple[Worktree, int]] = []
    snoozed: list[tuple[Worktree, int]] = []
    for chain in _chains(wts):
        into = snoozed if _row_band(wts[chain[0][0]]) == _BAND_SNOOZED else live
        into.extend((wts[i], depth) for i, depth in chain)
    return live, snoozed


def _chain_groups(rows: Sequence[tuple[Worktree, int]]) -> list[list[str]]:
    groups: list[list[str]] = []
    for wt, depth in rows:
        if depth == 0 or not groups:
            groups.append([str(wt.path)])
        else:
            groups[-1].append(str(wt.path))
    return groups


def _stack_rows(wts: list[Worktree]) -> list[tuple[Worktree, int]]:
    return [(wt, depth) for half in _split_snoozed(wts) for wt, depth in half]


def _tinted(name: str, repo_color: str | None, bold_plain: bool = False) -> Text:
    colorizer = CMUX_COLOR_ANSI.get(repo_color or "")
    if colorizer is None:
        return Text(name, style="bold") if bold_plain else Text(name)
    return Text.from_ansi(colorizer(name))


def _header_cells(
    repo_name: str, repo_color: str | None, ncols: int, *, hidden: bool = False
) -> list[Text]:
    blanks = [Text("") for _ in range(ncols - 1)]
    if hidden:
        return [Text.assemble((f"▸ {repo_name}", "dim"), (" (hidden)", "dim italic")), *blanks]
    head = _tinted(repo_name, repo_color, bold_plain=True)
    if CMUX_COLOR_ANSI.get(repo_color or "") is not None:
        head.stylize("bold")
    rule = "─" * max(3, _RULE_WIDTH - len(repo_name) - 1)
    return [Text.assemble(head, " ", (rule, "dim")), *blanks]


def _disclosure_row(head: Text, tail: Text, labels: tuple[str, ...]) -> list[Text]:
    # Index Title by label: show_cost appends `$` after it, so "last column" would be wrong.
    cells = [Text("") for _ in labels]
    cells[0] = head
    cells[labels.index("Title")] = tail
    return cells


def _hidden_cells(names: list[str], columns: tuple[str, ...], *, expanded: bool) -> list[Text]:
    noun = "repo" if len(names) == 1 else "repos"
    return _disclosure_row(
        Text(f"{'▾' if expanded else '▸'} {len(names)} {noun} hidden", style="dim"),
        Text("" if expanded else " · ".join(names), style="dim"),
        columns,
    )


def _snoozed_cells(labels: list[str], columns: tuple[str, ...], *, expanded: bool) -> list[Text]:
    return _disclosure_row(
        Text(f"{ROW_INDENT}{'▾' if expanded else '▸'} {len(labels)} snoozed", style="dim"),
        Text("" if expanded else " · ".join(labels), style="dim"),
        columns,
    )


def _status_glyph(*, muted: bool, snoozed: bool, nudge: bool) -> Text:
    """Mute wins; a snoozed row paints no bell, since pr-nudge is never blanked for it."""
    if muted:
        glyph = ICON_PR_MUTED
    elif not snoozed and nudge:
        glyph = ICON_PR_NUDGE
    else:
        return Text(" " * _STATUS_SLOT)
    return Text.assemble((glyph, "yellow"), " " * (_STATUS_SLOT - cell_len(glyph)))


def _workspace_cell(
    wt: Worktree,
    repo_color: str | None,
    *,
    muted: bool,
    nudge: bool,
    snoozed: bool = False,
    depth: int = 0,
) -> Text:
    cell = Text.assemble(
        _status_glyph(muted=muted, snoozed=snoozed, nudge=nudge),
        _tinted(_display_label(wt), repo_color, bold_plain=True),
    )
    if depth:
        cell = Text.assemble((f"{_STACK_INDENT}└ ", "dim"), cell)
    return Text.assemble(ROW_INDENT, cell)


def _counts(wt: Worktree) -> tuple[int, int, int] | None:
    parts = _cell(wt, "git-status").split()
    try:
        staged, unstaged, untracked = (int(p) for p in parts) if len(parts) == 3 else (None,) * 3
    except ValueError:
        return None
    return None if staged is None else (staged, unstaged, untracked)


def _dirty_cell(wt: Worktree) -> Text:
    counts = _counts(wt)
    if counts is None:
        return Text("")
    segs = [
        Text(f"{icon}{n}", style=style)
        for n, icon, style in zip(
            counts, (ICON_STAGED, ICON_UNSTAGED, ICON_UNTRACKED), ("green", "yellow", "grey50")
        )
        if n
    ]
    return Text(" ").join(segs) if segs else Text("")


def _session_wait_cell(raw: str, answer_state: str = "") -> Text:
    glyph = _WAIT_GLYPHS.get(raw)
    if glyph:
        return Text(glyph[0], style="bold yellow")
    read = answer_state.partition(" ")[0]
    if read == "unread":
        return Text(_ANSWER_UNREAD, style="bold cyan")
    if read == "read":
        return Text(_ANSWER_READ, style="grey50")
    return Text("")


def _session_wait_tooltip(raw: str, answer: str, answer_state: str) -> str | None:
    glyph = _WAIT_GLYPHS.get(raw)
    if glyph:
        return glyph[1]
    read, _, at = answer_state.partition(" ")
    if read not in ("unread", "read") or not answer:
        return None
    age = _age(at)
    return f"{'New' if read == 'unread' else 'Last'} answer{f' ({age} ago)' if age else ''}: {answer}"


def _ports(raw: str) -> list[str]:
    return [p for p in raw.split() if p.isdigit()]


def _ports_suffix(raw: str) -> Text:
    ports = _ports(raw)
    if not ports:
        return Text("")
    label = f" :{ports[0]}" + (f" +{len(ports) - 1}" if len(ports) > 1 else "")
    return Text(label, style=f"cyan link http://localhost:{ports[0]}")


def _int_pair(*raws: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(r or 0) for r in raws)
    except ValueError:
        return None


def _diff_comments_cell(raw: str) -> Text:
    n = _int_pair(raw)
    return Text(str(n[0]), style="cyan") if n and n[0] > 0 else Text("")


def _comments_cell(unaddressed_raw: str, total_raw: str) -> Text:
    pair = _int_pair(unaddressed_raw, total_raw)
    if pair is None:
        return Text("")
    unaddressed, total = pair
    if unaddressed <= 0:
        return Text(f"0/{total}", style="green") if total > 0 else Text("")
    label = f"{unaddressed}/{total}" if total > unaddressed else str(unaddressed)
    return Text(label, style="red")


def _tickets_of(payload: dict | None) -> list[dict]:
    return ((payload or {}).get("ticket") or {}).get("tickets") or []


def _ticket_ids(payload: dict | None, provider: str) -> str:
    # strip_control: ids come from the PR JSON snapshot, which no flat-cell filter covers.
    return strip_control(
        ", ".join(ticket_display(t, provider, missing="?") for t in _tickets_of(payload))
    )


def _linear_cells(payload: dict | None, provider: str) -> tuple[Text, Text]:
    tickets = _tickets_of(payload)
    if not tickets:
        return Text(""), Text("")
    ids = _ellipsize(_ticket_ids(payload, provider), _TICKET_MAX)
    icons = []
    for t in tickets:
        state = t.get("state")
        if not state:  # fetch failed: red "!" rather than the "known but unmapped" ◎
            icons.append(Text("!", style="bold red"))
        else:
            icon, style = _linear_status_icon(str(state))
            icons.append(Text(icon, style=style))
    return Text(ids, style="magenta"), Text(" ").join(icons)


def row_capabilities(
    wt: Worktree,
    repo_name: str,
    tickets_provider: str,
    *,
    has_workspace: bool = False,
) -> frozenset[str]:
    caps: set[str] = set()
    for stem, cap in (("pr-num", "pr"), ("pr-muted", "muted"), ("pr-snoozed", "snoozed")):
        if _cell(wt, stem):
            caps.add(cap)
    if tickets_provider != "none" and _tickets_of(find_pr_payload(wt.branch, repo_name)):
        caps.add("ticket")
    if has_workspace:
        caps.add("workspace")
    if wt.is_primary and wt.branch in MAIN_BRANCHES:
        caps.add("primary")
    return frozenset(caps)


def _cell_links(payload: dict | None, author: str) -> dict[str, str]:
    """Column label -> URL the cell hyperlinks to; only cached or pure-string URLs, never resolved."""
    links: dict[str, str] = {}
    pr_url = str((payload or {}).get("url") or "")
    if pr_url:
        links["PR"] = links[_APPROVAL_ICON] = links["💬"] = links["Title"] = pr_url
        links["CI"] = f"{pr_url}/checks"
    if author:
        links["Author"] = f"https://github.com/{author}"
    tickets = _tickets_of(payload)
    # Author-controlled: an ESC would end the OSC 8 sequence early.
    ticket_url = strip_control(str((tickets[0].get("url") if tickets else "") or ""))
    if ticket_url:
        links["Ticket"] = links[_STATUS_ICON] = ticket_url
    return links


def _apply_links(cells: list[Text], labels: tuple[str, ...], links: dict[str, str]) -> None:
    for i, label in enumerate(labels):
        url = links.get(label)
        if url and cells[i].plain.strip():  # no click target over blank padding
            cells[i].stylize(f"link {url}")


def _cost_cell(wt: Worktree) -> Text:
    total = read_worktree_cost(wt.path)
    if total <= 0:
        return Text("")  # blank, never $0.00: "never reported" is indistinguishable from free
    if total < 1:
        return Text(f"${total:.2f}", style="grey42")
    return Text(f"${total:.0f}", style="grey62")


def worktree_cells(
    wt: Worktree,
    repo_name: str,
    repo_color: str | None,
    tickets_provider: str,
    *,
    show_tickets: bool,
    show_cost: bool = False,
    depth: int = 0,
) -> list[Text]:
    def cell(stem: str) -> str:
        return _cell(wt, stem)

    payload = find_pr_payload(wt.branch, repo_name)
    num, state, ci = cell("pr-num"), cell("pr-state"), cell("pr-checks")
    author = cell("pr-author")
    state_icon, style = _STATE.get(state, (state, "white"))
    ticket, ticket_status = (
        _linear_cells(payload, tickets_provider)
        if tickets_provider != "none"
        else (Text(""), Text(""))
    )
    cells = [
        _workspace_cell(
            wt,
            repo_color,
            muted=bool(cell("pr-muted")),
            nudge=bool(cell("pr-nudge")),
            snoozed=bool(cell("pr-snoozed")),
            depth=depth,
        ),
        _session_wait_cell(cell("session-wait"), cell("session-answer-state")),
        Text(f"#{num}") if num else Text(""),
        _dirty_cell(wt),
        _diff_comments_cell(cell("diff-comments")),
        Text(state_icon, style=style) if state else Text(""),
        Text(ci, style=_CI_STYLE.get(ci, "white")) if ci else Text(""),
        _comments_cell(cell("pr-comments"), cell("pr-comments-total")),
    ]
    cells[0].append(_ports_suffix(cell("ports")))
    if show_tickets:
        cells += [ticket, ticket_status]
    cells += [
        Text(f"@{author}", style="cyan") if author else Text(""),
        Text(_ellipsize(cell("pr-title"), 48), style="grey62"),
    ]
    if show_cost:
        cells += [_cost_cell(wt)]
    _apply_links(
        cells,
        column_labels(show_tickets=show_tickets, show_cost=show_cost),
        _cell_links(payload, author),
    )
    return cells


_HEADER_TOOLTIPS: dict[str, str] = {
    "Workspace": "Workspace / branch name",
    _WAIT_ICON: (
        "What the session waits on: ✋ permission, ❓ question, 📋 plan;"
        " else ● unread answer, ○ read (hover for the answer)"
    ),
    "PR": "Pull-request number",
    "Author": "PR author (blank when it's mine)",
    _APPROVAL_ICON: "PR review state",
    "CI": "CI checks",
    "💬": "Unaddressed review comments (unaddressed / total)",
    "Ticket": "Delivered ticket id(s)",
    _STATUS_ICON: "Ticket workflow state",
    _DIRTY_ICON: "Uncommitted changes (staged / modified / untracked)",
    _DIFF_COMMENT_ICON: "Pending diff-viewer comments (local only — a sends them)",
    "Title": "PR title",
    "$": "Total Claude Code spend in this worktree",
}

_STATE_LABEL: dict[str, str] = {
    "APPROVED": "Approved",
    "OPEN": "Open",
    "DRAFT": "Draft",
    "REVIEW_REQUIRED": "Review required",
    "CHANGES_REQUESTED": "Changes requested",
    "MERGED": "Merged",
    "CLOSED": "Closed",
}

_CI_LABEL: dict[str, str] = {
    "✓": "CI passing",
    "✗": "CI failing",
    "•": "CI running",
    "?": "CI status unknown",
}


def _comments_tooltip(unaddressed_raw: str, total_raw: str) -> str | None:
    pair = _int_pair(unaddressed_raw, total_raw)
    if pair is None:
        return None
    unaddressed, total = pair
    if unaddressed <= 0:
        return f"all {total} review thread(s) addressed" if total > 0 else None
    if total > unaddressed:
        return f"{unaddressed} of {total} review threads unaddressed"
    return f"{unaddressed} unaddressed review thread(s)"


def _dirty_tooltip(wt: Worktree) -> str | None:
    counts = _counts(wt)
    if counts is None:
        return None
    segs = [f"{n} {word}" for n, word in zip(counts, ("staged", "modified", "untracked")) if n]
    return ", ".join(segs) or None


def _diff_comments_tooltip(raw: str) -> str | None:
    pair = _int_pair(raw)
    if pair is None or pair[0] <= 0:
        return None
    count = pair[0]
    return (
        f"{count} diff note{'' if count == 1 else 's'} waiting for this session — the daemon hands "
        "them over; `cockpit diff --comments` reads them in the worktree"
    )


def _ticket_status_tooltip(payload: dict | None, provider: str) -> str | None:
    tickets = _tickets_of(payload)
    if not tickets:
        return None
    parts = []
    for t in tickets:
        tid = ticket_display(t, provider, missing="?")
        state = t.get("state")
        parts.append(f"{tid}: {state}" if state else f"{tid}: state unavailable")
    return "; ".join(parts)


def row_tooltips(
    wt: Worktree,
    repo_name: str,
    tickets_provider: str,
    *,
    show_tickets: bool,
    show_cost: bool = False,
) -> list[str | None]:
    """Per-cell hover hints aligned to column_labels; None falls back to the column meaning."""

    def cell(stem: str) -> str:
        return _cell(wt, stem)

    payload = find_pr_payload(wt.branch, repo_name)
    if cell("pr-muted"):
        workspace: str | None = "Nudges muted"
    elif cell("pr-snoozed"):
        workspace = "Snoozed until a new comment or review"
    elif cell("pr-nudge"):
        workspace = "Nudge pending (CI / threads / conflicts)"
    else:
        workspace = None
    full_label = _full_label(wt)
    if full_label != _display_label(wt):
        workspace = f"{full_label} — {workspace}" if workspace else full_label
    ports = _ports(cell("ports"))
    if ports:
        listening = (
            f"Listening on {', '.join(':' + p for p in ports)} — http://localhost:{ports[0]}"
        )
        workspace = f"{workspace} — {listening}" if workspace else listening

    tips: list[str | None] = [
        workspace,
        _session_wait_tooltip(cell("session-wait"), cell("session-answer"), cell("session-answer-state")),
        None,
        _dirty_tooltip(wt),
        _diff_comments_tooltip(cell("diff-comments")),
        _STATE_LABEL.get(cell("pr-state")),
        _CI_LABEL.get(cell("pr-checks")),
        _comments_tooltip(cell("pr-comments"), cell("pr-comments-total")),
    ]
    if show_tickets:
        has = tickets_provider != "none"
        tips += [
            (_ticket_ids(payload, tickets_provider) or None) if has else None,
            _ticket_status_tooltip(payload, tickets_provider) if has else None,
        ]
    tips += [None, None]
    if show_cost:
        total = read_worktree_cost(wt.path)
        tips += [f"${total:.2f} across all sessions here" if total > 0 else None]
    labels = column_labels(show_tickets=show_tickets, show_cost=show_cost)
    for label, url in _cell_links(payload, cell("pr-author")).items():
        i = labels.index(label)
        tips[i] = f"{tips[i]} — {url}" if tips[i] else url
    return tips


class WorktreeTable(DataTable):
    DEFAULT_CSS = """
    WorktreeTable { width: 1fr; height: 1fr; }
    """

    # Enter raises FocusRequest instead of RowSelected, which a single click also raises.
    BINDINGS: ClassVar[list[BindingType]] = [Binding("enter", "request_focus", "Focus", show=False)]

    class FocusRequest(Message):
        def __init__(self, path: str) -> None:
            self.path = path
            super().__init__()

    class NewRequest(Message):
        """Double-click on a repo header."""

    class HiddenToggle(Message):
        """Single click or Enter on the `▸ N repos hidden` row."""

    class SnoozedToggle(Message):
        def __init__(self, repo_name: str) -> None:
            self.repo_name = repo_name
            super().__init__()

    def __init__(
        self, *, show_tickets: bool = False, show_cost: bool = False, **kwargs: object
    ) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._show_tickets = show_tickets
        self._show_cost = show_cost
        self._row_caps: dict[str, frozenset[str]] = {}
        self._row_repo: dict[str, str] = {}  # row key -> repo display name, also for headers
        self._repo_color: dict[str, str | None] = {}
        self._cell_tooltips: dict[str, list[str | None]] = {}
        # Recorded from the render so `A` and `z` never re-derive fold / chain membership.
        self._snoozed_paths: dict[str, list[str]] = {}
        self._chain_paths: dict[str, list[str]] = {}

    def _labels(self) -> tuple[str, ...]:
        return column_labels(show_tickets=self._show_tickets, show_cost=self._show_cost)

    def on_mount(self) -> None:
        self.cursor_type = "row"
        self.zebra_stripes = True
        self.add_columns(*self._labels())

    def _current_row_key(self) -> str | None:
        if not self.row_count:
            return None
        row_key, _ = self.coordinate_to_cell_key(self.cursor_coordinate)
        return row_key.value

    def current_path(self) -> str | None:
        key = self._current_row_key()
        return None if key is None or _is_sentinel(key) else key

    def move_cursor_to_key(self, key: str) -> bool:
        try:
            self.move_cursor(row=self.get_row_index(key))
        except RowDoesNotExist:
            return False
        return True

    def current_repo_name(self) -> str | None:
        key = self._current_row_key()
        return self._row_repo.get(key) if key is not None else None

    def current_repo_color(self) -> str | None:
        name = self.current_repo_name()
        return self._repo_color.get(name) if name is not None else None

    def snoozed_paths(self, repo_name: str | None) -> list[str]:
        return [] if repo_name is None else list(self._snoozed_paths.get(repo_name, ()))

    def chain_paths(self, path: str) -> list[str]:
        return list(self._chain_paths.get(path, (path,)))

    def current_capabilities(self) -> frozenset[str] | None:
        key = self._current_row_key()
        return None if key is None else self._row_caps.get(key, frozenset())

    def watch_hover_coordinate(self, old: Coordinate, value: Coordinate) -> None:
        super().watch_hover_coordinate(old, value)
        tip = self._tooltip_for(value)
        self.tooltip = None if tip is None else Content(tip)  # Content: cell text is not markup

    def _tooltip_for(self, coord: Coordinate) -> str | None:
        labels = self._labels()
        col = coord.column
        if not 0 <= col < len(labels):
            return None
        header = _HEADER_TOOLTIPS.get(labels[col])
        if coord.row < 0:
            return header
        try:
            row_key, _ = self.coordinate_to_cell_key(coord)
        except CellDoesNotExist:
            return header
        tips = self._cell_tooltips.get(row_key.value or "")
        if tips and col < len(tips) and tips[col]:
            return tips[col]
        return header

    def _disclosure_message(self, key: str | None) -> Message | None:
        if key == HIDDEN_ROW_KEY:
            return self.HiddenToggle()
        if key is not None and key.startswith(SNOOZED_KEY_PREFIX):
            return self.SnoozedToggle(key[len(SNOOZED_KEY_PREFIX) :])
        return None

    def action_request_focus(self) -> None:
        opened = self._disclosure_message(self._current_row_key())
        if opened is not None:
            self.post_message(opened)
            return
        path = self.current_path()
        if path:
            self.post_message(self.FocusRequest(path))

    def on_click(self, event: events.Click) -> None:
        # This runs before DataTable._on_click moves the cursor, so move it here first.
        style = getattr(event, "style", None)
        row = style.meta.get("row") if style is not None else None
        if isinstance(row, int) and row >= 0:
            self.cursor_coordinate = Coordinate(row, self.cursor_coordinate.column)
        opened = self._disclosure_message(self._current_row_key())
        if opened is not None:
            self.post_message(opened)
            return
        if getattr(event, "chain", 1) >= 2:
            path = self.current_path()
            if path:
                self.post_message(self.FocusRequest(path))
            elif self._current_row_key() is not None:
                self.post_message(self.NewRequest())

    def _add_worktree_row(
        self,
        wt: Worktree,
        depth: int,
        *,
        repo_name: str,
        cache_key: str,
        repo_color: str | None,
        tickets_provider: str,
        workspace_paths: set[Path],
    ) -> None:
        key = str(wt.path)
        self.add_row(
            *worktree_cells(
                wt,
                cache_key,
                repo_color,
                tickets_provider,
                show_tickets=self._show_tickets,
                show_cost=self._show_cost,
                depth=depth,
            ),
            key=key,
        )
        self._row_caps[key] = row_capabilities(
            wt, cache_key, tickets_provider, has_workspace=wt.path.resolve() in workspace_paths
        )
        self._row_repo[key] = repo_name
        self._cell_tooltips[key] = row_tooltips(
            wt,
            cache_key,
            tickets_provider,
            show_tickets=self._show_tickets,
            show_cost=self._show_cost,
        )

    def update_inventory(
        self,
        inventory: Inventory,
        workspace_paths: set[Path] | None = None,
        hidden_repos: set[str] | None = None,
        expanded: bool = False,
        expanded_snoozed: set[str] | None = None,
    ) -> None:
        """Rebuild rows, keeping the cursor on the same row index."""
        ws = workspace_paths or set()
        parked = hidden_repos or set()
        open_snoozed = expanded_snoozed or set()
        saved = self.cursor_row
        self.clear()
        # clear() keeps auto columns at their widest-ever width; reset them.
        for column in self.columns.values():
            column.content_width = column.label.cell_len
        self._row_caps = {}
        self._row_repo = {}
        self._repo_color = {}
        self._cell_tooltips = {}
        self._snoozed_paths = {}
        self._chain_paths = {}
        columns = self._labels()
        ncols = len(columns)
        for repo_name, cache_key, repo_color, tickets_provider, wts in inventory:
            self._repo_color[repo_name] = repo_color
            hkey = f"{HEADER_KEY_PREFIX}{repo_name}"
            self.add_row(
                *_header_cells(repo_name, repo_color, ncols, hidden=repo_name in parked), key=hkey
            )
            self._row_caps[hkey] = frozenset({HEADER_CAP})
            self._row_repo[hkey] = repo_name
            add_worktree_row = partial(
                self._add_worktree_row,
                repo_name=repo_name,
                cache_key=cache_key,
                repo_color=repo_color,
                tickets_provider=tickets_provider,
                workspace_paths=ws,
            )
            live, snoozed = _split_snoozed(wts)
            for group in _chain_groups(live) + _chain_groups(snoozed):
                for member in group:
                    self._chain_paths[member] = group
            for wt, depth in live:
                add_worktree_row(wt, depth)
            if snoozed:
                open_here = repo_name in open_snoozed
                skey = snoozed_row_key(repo_name)
                self.add_row(
                    *_snoozed_cells([_full_label(wt) for wt, _ in snoozed], columns, expanded=open_here),
                    key=skey,
                )
                self._row_caps[skey] = frozenset(
                    {SNOOZED_CAP, FOLD_CAP} | ({EXPANDED_CAP} if open_here else set())
                )
                self._row_repo[skey] = repo_name
                self._snoozed_paths[repo_name] = [str(wt.path) for wt, _ in snoozed]
                self._row_caps[hkey] = frozenset({HEADER_CAP, FOLD_CAP})
                if open_here:
                    for wt, depth in snoozed:
                        add_worktree_row(wt, depth)
        collapsed = sorted(parked - {name for name, *_ in inventory})
        hidden_start = self.row_count  # the cursor-skip loop below stops here
        if collapsed:
            self.add_row(*_hidden_cells(collapsed, columns, expanded=expanded), key=HIDDEN_ROW_KEY)
            self._row_caps[HIDDEN_ROW_KEY] = frozenset(
                {HEADER_CAP, HIDDEN_CAP} | ({EXPANDED_CAP} if expanded else set())
            )
            if expanded:
                for repo_name in collapsed:
                    hkey = f"{HEADER_KEY_PREFIX}{repo_name}"
                    self.add_row(*_header_cells(repo_name, None, ncols, hidden=True), key=hkey)
                    self._row_caps[hkey] = frozenset({HEADER_CAP, PARKED_CAP})
                    self._row_repo[hkey] = repo_name
        if self.row_count:
            target = min(saved, self.row_count - 1)
            self.move_cursor(row=target)
            # Hop off consecutive group headers so the first render selects a worktree row.
            key = self._current_row_key()
            while key and key.startswith(HEADER_KEY_PREFIX) and target + 1 < hidden_start:
                target += 1
                self.move_cursor(row=target)
                key = self._current_row_key()
