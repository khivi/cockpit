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
    load_pr_payloads_by_branch,
    read_text,
    read_worktree_cost,
    strip_control,
    ticket_display,
)
from cockpit.lib.cmux import DEVDONE_ICON
from cockpit.lib.colors import CMUX_COLOR_ANSI
from cockpit.lib.constants import MAIN_BRANCHES
from cockpit.lib.footer import (
    _PR_STATE_ICON,
    ICON_PR_MUTED,
    ICON_PR_NUDGE,
    ICON_PR_REVIEW,
    ICON_STAGED,
    ICON_UNSTAGED,
    ICON_UNTRACKED,
)
from cockpit.lib.git import Worktree
from cockpit.lib.stacks import stack_order
from cockpit.tui.widgets.tickets_screen import _age, _ellipsize

_APPROVAL_ICON = "🔀"
_STATUS_ICON = "📍"
_DIRTY_ICON = ICON_UNSTAGED
_DIFF_COMMENT_ICON = "📝"
_WAIT_ICON = "✋"

# (needle, icon, style): first case-insensitive substring match wins, so specific names precede bare ones.
# Shares no glyph with the PR-state column (`_STATE`), so a ticket state never reads as a PR state.
_LINEAR_STATUS_ICONS: tuple[tuple[str, str, str], ...] = (
    ("cancel", "🚫", "red"),
    ("duplicate", "🚫", "red"),
    ("dev done", DEVDONE_ICON, "green"),
    ("blocked", "🧱", "red"),
    ("on hold", "🧱", "red"),
    ("planned", "📅", "grey50"),
    ("accepted", "⬜", "grey50"),
    ("review", "🔍", "yellow"),
    ("progress", "🚧", "cyan"),
    ("doing", "🚧", "cyan"),
    ("ongoing", "🚧", "cyan"),
    ("started", "🚧", "cyan"),
    ("merged", "🟢", "green"),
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
_MERGE_DONE_ICON = "🟢"


def _linear_status_icon(state: str) -> tuple[str, str]:
    low = state.lower()
    for needle, icon, style in _LINEAR_STATUS_ICONS:
        if needle in low:
            return icon, style
    return _LINEAR_STATUS_FALLBACK


# (display name, cache key/nwo, sidebar_color, tickets provider, worktrees); PR cache is keyed by nwo, not label.
Inventory = list[tuple[str, str, str | None, str, list[Worktree]]]

# NUL-led row keys can never collide with worktree paths (absolute).
HEADER_KEY_PREFIX = "\x00hdr:"
HIDDEN_ROW_KEY = f"{HEADER_KEY_PREFIX}\x00hidden"
# Not under HEADER_KEY_PREFIX: the cursor-skip loop must stop on it (it is where `z` lands the cursor).
SNOOZED_KEY_PREFIX = "\x00snz:"


def snoozed_row_key(repo_name: str) -> str:
    return f"{SNOOZED_KEY_PREFIX}{repo_name}"


# Capability tokens handed to the footer for non-worktree rows.
HEADER_CAP = "header"
HIDDEN_CAP = "hiddenrow"
EXPANDED_CAP = "expanded"
PARKED_CAP = "parked"
# Never paired with HEADER_CAP, which would hide `z` and advertise `h` (park the whole repo).
SNOOZED_CAP = "snoozedrow"
FOLD_CAP = "snoozedfold"  # repo header / snoozed row of a repo that has a fold

_STATE = {
    "APPROVED": (_PR_STATE_ICON["APPROVED"], "green"),
    "OPEN": (_PR_STATE_ICON["OPEN"], "cyan"),
    "DRAFT": (_PR_STATE_ICON["DRAFT"], "grey50"),
    "REVIEW_REQUIRED": (_PR_STATE_ICON["REVIEW_REQUIRED"], "yellow"),
    "CHANGES_REQUESTED": (_PR_STATE_ICON["CHANGES_REQUESTED"], "red"),
    "MERGED": (_PR_STATE_ICON["MERGED"], "magenta"),
    "CLOSED": (_PR_STATE_ICON["CLOSED"], "red"),
}
_STATE_LABEL = {k: k.replace("_", " ").capitalize() for k in _STATE}
_CI_STYLE = {"✓": "green", "✗": "red", "•": "yellow", "?": "grey50"}
_CI_LABEL = {
    "✓": "CI passing",
    "✗": "CI failing",
    "•": "CI running",
    "?": "CI status unknown",
}

_WAIT_GLYPHS: dict[str, tuple[str, str]] = {
    "permission": ("✋", "Waiting on a permission prompt"),
    "question": ("❓", "Waiting on your answer to a question"),
    "plan": ("📋", "Waiting on plan approval"),
}
_ANSWER_UNREAD = "●"
# A session started in another workspace has `cd`'d into this worktree.
_HELD_ICON = "⇢"
_ANSWER_READ = "○"

ROW_INDENT = "   "
_STACK_INDENT = "  "
_STATUS_SLOT = 3  # cells: widest glyph (2) + space; every row pays it so labels align
# Covers a typical widest row, deliberately not a stacked one; pinned by
# `test_a_typical_widest_row_fits_the_header_rule`.
_RULE_WIDTH = 29
_LABEL_MAX = 22
_TICKET_MAX = 18
_BAND_SNOOZED = 2


def _cell(stem: str, wt: Worktree) -> str:
    return read_text(cwd_cache(stem, wt.path))


def _int(raw: str) -> int | None:
    try:
        return int(raw or 0)
    except ValueError:
        return None


def _tinted(name: str, color: str | None) -> Text:
    colorizer = CMUX_COLOR_ANSI.get(color or "")
    if colorizer is None:
        return Text(name, style="bold")
    head = Text.from_ansi(colorizer(name))
    head.stylize("bold")
    return head


def column_labels(*, show_tickets: bool, show_cost: bool = False) -> tuple[str, ...]:
    cols = [
        "Workspace",
        _WAIT_ICON,
        "PR",
        _DIRTY_ICON,
        _DIFF_COMMENT_ICON,
        _APPROVAL_ICON,
        "CI",
        "💬",
    ]
    if show_tickets:
        cols += ["Ticket", _STATUS_ICON]
    cols += ["Author", "Title"]
    return tuple(cols + ["$"] * show_cost)


def _full_label(wt: Worktree) -> str:
    return wt.label or wt.short


def _display_label(wt: Worktree) -> str:
    label = _ellipsize(_full_label(wt), _LABEL_MAX)
    return f"🔒 {label}" if wt.locked else label


def _row_band(wt: Worktree) -> int:
    """0 live, 1 coworker PR under review, 2 snoozed (snooze outranks review)."""
    if _cell("pr-snoozed", wt):
        return _BAND_SNOOZED
    return 1 if _cell("pr-author", wt) else 0


def _chains(wts: list[Worktree]) -> list[list[tuple[int, int]]]:
    """Stacked chains as [(index into wts, depth)] tip first, banded by tip (stable sort)."""
    chains: list[list[tuple[int, int]]] = []
    path_of = {wt.branch: wt.path for wt in wts}
    for i, depth in stack_order(
        [wt.branch for wt in wts],
        lambda b: read_text(cwd_cache("pr-base", path_of[b])) if b in path_of else "",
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


def _header_cells(
    repo_name: str, repo_color: str | None, ncols: int, *, hidden: bool = False
) -> list[Text]:
    if hidden:
        head = Text.assemble((f"▸ {repo_name}", "dim"), (" (hidden)", "dim italic"))
    else:
        rule = "─" * max(3, _RULE_WIDTH - len(repo_name) - 1)
        head = Text.assemble(_tinted(repo_name, repo_color), " ", (rule, "dim"))
    return [head, *(Text("") for _ in range(ncols - 1))]


def _disclosure_row(head: Text, tail: Text, labels: tuple[str, ...]) -> list[Text]:
    # Tail goes in Title by label: `$` may follow Title, so "last column" is wrong.
    cells = [Text("") for _ in labels]
    cells[0] = head
    cells[labels.index("Title")] = tail
    return cells


def _fold_cells(
    head: str, names: list[str], columns: tuple[str, ...], expanded: bool
) -> list[Text]:
    return _disclosure_row(
        Text(head, style="dim"),
        Text("" if expanded else " · ".join(names), style="dim"),
        columns,
    )


def _hidden_cells(
    names: list[str], columns: tuple[str, ...], *, expanded: bool
) -> list[Text]:
    noun = "repo" if len(names) == 1 else "repos"
    return _fold_cells(
        f"{'▾' if expanded else '▸'} {len(names)} {noun} hidden",
        names,
        columns,
        expanded,
    )


def _snoozed_cells(
    labels: list[str], columns: tuple[str, ...], *, expanded: bool
) -> list[Text]:
    return _fold_cells(
        f"{ROW_INDENT}{'▾' if expanded else '▸'} {len(labels)} snoozed",
        labels,
        columns,
        expanded,
    )


def _status_glyph(
    *, muted: bool, snoozed: bool, nudge: bool, review: bool = False
) -> Text:
    # Snooze paints no glyph but still suppresses the bell (a snoozed PR never nudges).
    if muted:
        glyph, style = ICON_PR_MUTED, "yellow"
    elif nudge and not snoozed:
        glyph, style = ICON_PR_NUDGE, "yellow"
    elif review:
        glyph, style = ICON_PR_REVIEW, ""
    else:
        return Text(" " * _STATUS_SLOT)
    return Text.assemble((glyph, style), " " * (_STATUS_SLOT - cell_len(glyph)))


def _workspace_cell(
    wt: Worktree,
    repo_color: str | None,
    *,
    muted: bool,
    nudge: bool,
    snoozed: bool = False,
    review: bool = False,
    depth: int = 0,
) -> Text:
    label = _display_label(wt)
    colorizer = CMUX_COLOR_ANSI.get(repo_color or "")
    name = (
        Text.from_ansi(colorizer(label))
        if colorizer is not None
        else Text(label, style="bold")
    )
    cell = Text.assemble(
        _status_glyph(muted=muted, snoozed=snoozed, nudge=nudge, review=review), name
    )
    if depth:
        cell = Text.assemble((f"{_STACK_INDENT}└ ", "dim"), cell)
    return Text.assemble(ROW_INDENT, cell)


def _git_status(wt: Worktree) -> tuple[int, int, int] | None:
    parts = _cell("git-status", wt).split()
    try:
        s, u, t = (int(p) for p in parts)
    except ValueError:
        return None
    return s, u, t


def _dirty_cell(wt: Worktree) -> Text:
    counts = _git_status(wt)
    if counts is None:
        return Text("")
    icons = (
        (ICON_STAGED, "green"),
        (ICON_UNSTAGED, "yellow"),
        (ICON_UNTRACKED, "grey50"),
    )
    segs = [
        Text(f"{icon}{n}", style=style)
        for (icon, style), n in zip(icons, counts, strict=True)
        if n
    ]
    return Text(" ").join(segs)


def _session_wait_cell(raw: str, answer_state: str = "", held_by: str = "") -> Text:
    if glyph := _WAIT_GLYPHS.get(raw):
        return Text(glyph[0], style="bold yellow")
    if held_by:
        return Text(_HELD_ICON, style="bold magenta")
    read = answer_state.partition(" ")[0]
    if read == "unread":
        return Text(_ANSWER_UNREAD, style="bold cyan")
    if read == "read":
        return Text(_ANSWER_READ, style="grey50")
    return Text("")


def _session_wait_tooltip(
    raw: str, answer: str, answer_state: str, held_by: str = ""
) -> str | None:
    if glyph := _WAIT_GLYPHS.get(raw):
        return glyph[1]
    if held_by:
        return f"Worked on by the session in {held_by} — f focuses it"
    read, _, at = answer_state.partition(" ")
    if read not in ("unread", "read") or not answer:
        return None
    age = _age(at)
    return f"{'New answer' if read == 'unread' else 'Last answer'}{f' ({age} ago)' if age else ''}: {answer}"


def _ports(raw: str) -> list[str]:
    return [p for p in raw.split() if p.isdigit()]


def _ports_suffix(raw: str) -> Text:
    ports = _ports(raw)
    if not ports:
        return Text("")
    label = f" :{ports[0]}" + (f" +{len(ports) - 1}" if len(ports) > 1 else "")
    return Text(label, style=f"cyan link http://localhost:{ports[0]}")


def _diff_comments_cell(raw: str) -> Text:
    count = _int(raw)
    return Text(str(count), style="cyan") if count and count > 0 else Text("")


def _comments_cell(unaddressed_raw: str, total_raw: str) -> Text:
    unaddressed, total = _int(unaddressed_raw), _int(total_raw)
    if unaddressed is None or total is None:
        return Text("")
    if unaddressed <= 0:
        return Text(f"0/{total}", style="green") if total > 0 else Text("")
    label = f"{unaddressed}/{total}" if total > unaddressed else str(unaddressed)
    return Text(label, style="red")


def _tickets_of(payload: dict | None) -> list[dict]:
    return ((payload or {}).get("ticket") or {}).get("tickets") or []


def _ticket_ids(payload: dict | None, provider: str) -> str:
    # Payload ids reach no other filter, so sanitize here.
    return strip_control(
        ", ".join(
            ticket_display(t, provider, missing="?") for t in _tickets_of(payload)
        )
    )


def _linear_cells(payload: dict | None, provider: str) -> tuple[Text, Text]:
    tickets = _tickets_of(payload)
    if not tickets:
        return Text(""), Text("")
    icons = []
    for t in tickets:
        state = t.get("state")
        if not state:  # fetch failed: flag red rather than the neutral fallback
            icons.append(Text("!", style="bold red"))
        else:
            done = t.get("done")
            if done == "dev":
                icon, style = DEVDONE_ICON, "green"
            elif done == "merge":
                icon, style = _MERGE_DONE_ICON, "green"
            else:
                icon, style = _linear_status_icon(str(state))
            icons.append(Text(icon, style=style))
    ids = _ellipsize(_ticket_ids(payload, provider), _TICKET_MAX)
    return Text(ids, style="magenta"), Text(" ").join(icons)


def row_capabilities(
    wt: Worktree,
    tickets_provider: str,
    *,
    payload: dict | None,
    has_workspace: bool = False,
) -> frozenset[str]:
    caps: set[str] = set()
    for stem, cap in (
        ("pr-num", "pr"),
        ("pr-muted", "muted"),
        ("pr-snoozed", "snoozed"),
    ):
        if _cell(stem, wt):
            caps.add(cap)
    if tickets_provider != "none" and _tickets_of(payload):
        caps.add("ticket")
    if has_workspace:
        caps.add("workspace")
    # Only on a main branch: a primary checkout on a feature branch tears the branch down on close.
    if wt.is_primary and wt.branch in MAIN_BRANCHES:
        caps.add("primary")
    return frozenset(caps)


def _cell_links(
    payload: dict | None, author: str, *, show_tickets: bool
) -> dict[str, str]:
    """Column label -> OSC 8 hyperlink target; nothing here may shell out."""
    links: dict[str, str] = {}
    if pr_url := str((payload or {}).get("url") or ""):
        links["PR"] = links[_APPROVAL_ICON] = links["💬"] = links["Title"] = pr_url
        links["CI"] = f"{pr_url}/checks"
    if author:
        links["Author"] = f"https://github.com/{author}"
    tickets = _tickets_of(payload) if show_tickets else []
    # Ticket URL is author-controlled (PR body footer): an ESC would end the OSC 8 early.
    if ticket_url := strip_control(
        str((tickets[0].get("url") if tickets else "") or "")
    ):
        links["Ticket"] = links[_STATUS_ICON] = ticket_url
    return links


def _cost_cell(wt: Worktree) -> Text:
    total = read_worktree_cost(wt.path)
    if total <= 0:
        return Text("")
    if total < 1:
        return Text(f"${total:.2f}", style="grey42")
    return Text(f"${total:.0f}", style="grey62")


def worktree_cells(
    wt: Worktree,
    repo_color: str | None,
    tickets_provider: str,
    *,
    payload: dict | None,
    show_tickets: bool,
    show_cost: bool = False,
    depth: int = 0,
) -> list[Text]:
    num, state, ci = _cell("pr-num", wt), _cell("pr-state", wt), _cell("pr-checks", wt)
    title, author = _cell("pr-title", wt), _cell("pr-author", wt)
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
            muted=bool(_cell("pr-muted", wt)),
            nudge=bool(_cell("pr-nudge", wt)),
            snoozed=bool(_cell("pr-snoozed", wt)),
            review=bool(author),
            depth=depth,
        ),
        _session_wait_cell(
            _cell("session-wait", wt),
            _cell("session-answer-state", wt),
            _cell("held-by", wt),
        ),
        Text(f"#{num}") if num else Text(""),
        _dirty_cell(wt),
        _diff_comments_cell(_cell("diff-comments", wt)),
        Text(state_icon, style=style) if state else Text(""),
        Text(ci, style=_CI_STYLE.get(ci, "white")) if ci else Text(""),
        _comments_cell(_cell("pr-comments", wt), _cell("pr-comments-total", wt)),
    ]
    cells[0].append(_ports_suffix(_cell("ports", wt)))
    if show_tickets:
        cells += [ticket, ticket_status]
    cells += [
        Text(f"@{author}", style="cyan") if author else Text(""),
        Text(_ellipsize(title, 48), style="grey62"),
    ]
    if show_cost:
        cells.append(_cost_cell(wt))
    links = _cell_links(payload, author, show_tickets=show_tickets)
    for i, label in enumerate(
        column_labels(show_tickets=show_tickets, show_cost=show_cost)
    ):
        url = links.get(label)
        # a link over blank padding is an empty click target
        if url and cells[i].plain.strip():
            cells[i].stylize(f"link {url}")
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


def _comments_tooltip(unaddressed_raw: str, total_raw: str) -> str | None:
    unaddressed, total = _int(unaddressed_raw), _int(total_raw)
    if unaddressed is None or total is None:
        return None
    if unaddressed <= 0:
        return f"all {total} review thread(s) addressed" if total > 0 else None
    if total > unaddressed:
        return f"{unaddressed} of {total} review threads unaddressed"
    return f"{unaddressed} unaddressed review thread(s)"


def _dirty_tooltip(wt: Worktree) -> str | None:
    counts = _git_status(wt)
    if counts is None:
        return None
    words = ("staged", "modified", "untracked")
    return (
        ", ".join(f"{n} {w}" for w, n in zip(words, counts, strict=True) if n) or None
    )


def _diff_comments_tooltip(raw: str) -> str | None:
    count = _int(raw)
    if not count or count <= 0:
        return None
    return (
        f"{count} diff note{'' if count == 1 else 's'} waiting for this session — the daemon hands "
        "them over; `cockpit diff --comments` reads them in the worktree"
    )


def _ticket_status_tooltip(payload: dict | None, provider: str) -> str | None:
    parts = []
    for t in _tickets_of(payload):
        tid = ticket_display(t, provider, missing="?")
        state = t.get("state")
        parts.append(f"{tid}: {state}" if state else f"{tid}: state unavailable")
    # Payload text reaches no `read_text`, so it is sanitized here, as in `_ticket_ids`.
    return strip_control("; ".join(parts)) or None


def row_tooltips(
    wt: Worktree,
    tickets_provider: str,
    *,
    payload: dict | None,
    show_tickets: bool,
    show_cost: bool = False,
) -> list[str | None]:
    if _cell("pr-muted", wt):
        workspace: str | None = "Nudges muted"
    elif _cell("pr-snoozed", wt):
        workspace = "Snoozed until a new comment or review"
    elif _cell("pr-nudge", wt):
        workspace = "Nudge pending (CI / threads / conflicts)"
    elif _cell("pr-author", wt):
        workspace = f"Reviewing @{_cell('pr-author', wt)}'s PR"
    else:
        workspace = None
    full_label = _full_label(wt)
    if full_label != _display_label(wt):
        workspace = f"{full_label} — {workspace}" if workspace else full_label
    if ports := _ports(_cell("ports", wt)):
        listening = (
            f"Listening on {', '.join(':' + p for p in ports)}"
            f" — http://localhost:{ports[0]}"
        )
        workspace = f"{workspace} — {listening}" if workspace else listening

    tips: list[str | None] = [
        workspace,
        _session_wait_tooltip(
            _cell("session-wait", wt),
            _cell("session-answer", wt),
            _cell("session-answer-state", wt),
            _cell("held-by", wt),
        ),
        None,
        _dirty_tooltip(wt),
        _diff_comments_tooltip(_cell("diff-comments", wt)),
        _STATE_LABEL.get(_cell("pr-state", wt)),
        _CI_LABEL.get(_cell("pr-checks", wt)),
        _comments_tooltip(_cell("pr-comments", wt), _cell("pr-comments-total", wt)),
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
        tips.append(f"${total:.2f} across all sessions here" if total > 0 else None)
    labels = column_labels(show_tickets=show_tickets, show_cost=show_cost)
    for label, url in _cell_links(
        payload, _cell("pr-author", wt), show_tickets=show_tickets
    ).items():
        i = labels.index(label)
        tips[i] = f"{tips[i]} — {url}" if tips[i] else url
    return tips


class WorktreeTable(DataTable):
    DEFAULT_CSS = """
    WorktreeTable { width: 1fr; height: 1fr; }
    """

    # Enter raises FocusRequest instead of RowSelected (which a single click also raises).
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "request_focus", "Focus", show=False)
    ]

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
        self._row_repo: dict[
            str, str
        ] = {}  # row key -> repo display name (also for headers)
        self._repo_color: dict[str, str | None] = {}
        self._cell_tooltips: dict[str, list[str | None]] = {}
        # Recorded off the render so `A` and `z` never re-derive fold / chain membership.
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
        return self.coordinate_to_cell_key(self.cursor_coordinate)[0].value

    def current_path(self) -> str | None:
        key = self._current_row_key()
        return None if key is None or key.startswith("\x00") else key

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
        return (
            list(self._snoozed_paths.get(repo_name, ()))
            if repo_name is not None
            else []
        )

    def chain_paths(self, path: str) -> list[str]:
        return list(self._chain_paths.get(path, (path,)))

    def current_capabilities(self) -> frozenset[str] | None:
        key = self._current_row_key()
        return None if key is None else self._row_caps.get(key, frozenset())

    def watch_hover_coordinate(self, old: Coordinate, value: Coordinate) -> None:
        super().watch_hover_coordinate(old, value)
        tip = self._tooltip_for(value)
        self.tooltip = (
            None if tip is None else Content(tip)
        )  # Content: cell text must not parse as markup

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
        return tips[col] if tips and col < len(tips) and tips[col] else header

    def _disclosure_message(self, key: str | None) -> Message | None:
        if key == HIDDEN_ROW_KEY:
            return self.HiddenToggle()
        if key is not None and key.startswith(SNOOZED_KEY_PREFIX):
            return self.SnoozedToggle(key[len(SNOOZED_KEY_PREFIX) :])
        return None

    def action_request_focus(self) -> None:
        if (opened := self._disclosure_message(self._current_row_key())) is not None:
            self.post_message(opened)
        elif path := self.current_path():
            self.post_message(self.FocusRequest(path))

    def on_click(self, event: events.Click) -> None:
        # Runs before DataTable._on_click moves the cursor, so resolve the clicked row ourselves.
        style = getattr(event, "style", None)
        row = style.meta.get("row") if style is not None else None
        if isinstance(row, int) and row >= 0:
            self.cursor_coordinate = Coordinate(row, self.cursor_coordinate.column)
        if (opened := self._disclosure_message(self._current_row_key())) is not None:
            self.post_message(opened)
            return
        if getattr(event, "chain", 1) >= 2:
            if path := self.current_path():
                self.post_message(self.FocusRequest(path))
            elif self._current_row_key() is not None:
                self.post_message(self.NewRequest())

    def _add_header(
        self,
        repo_name: str,
        color: str | None,
        ncols: int,
        caps: set[str],
        *,
        hidden: bool,
    ) -> str:
        key = f"{HEADER_KEY_PREFIX}{repo_name}"
        self.add_row(*_header_cells(repo_name, color, ncols, hidden=hidden), key=key)
        self._row_caps[key] = frozenset(caps)
        self._row_repo[key] = repo_name
        return key

    def _add_worktree_row(
        self,
        wt: Worktree,
        depth: int,
        *,
        repo_name: str,
        payloads: dict[str, dict],
        repo_color: str | None,
        tickets_provider: str,
        workspace_paths: set[Path],
    ) -> None:
        key = str(wt.path)
        kw = {"show_tickets": self._show_tickets, "show_cost": self._show_cost}
        payload = payloads.get(wt.branch)
        self.add_row(
            *worktree_cells(
                wt,
                repo_color,
                tickets_provider,
                depth=depth,
                payload=payload,
                **kw,
            ),
            key=key,
        )
        self._row_caps[key] = row_capabilities(
            wt,
            tickets_provider,
            has_workspace=wt.path.resolve() in workspace_paths,
            payload=payload,
        )
        self._row_repo[key] = repo_name
        self._cell_tooltips[key] = row_tooltips(
            wt, tickets_provider, payload=payload, **kw
        )

    def update_inventory(
        self,
        inventory: Inventory,
        workspace_paths: set[Path] | None = None,
        hidden_repos: set[str] | None = None,
        expanded: bool = False,
        expanded_snoozed: set[str] | None = None,
    ) -> None:
        ws = workspace_paths or set()
        parked = hidden_repos or set()
        open_snoozed = expanded_snoozed or set()
        saved = self.cursor_row
        # A cursor the user left on a header stays (`a` there asks the whole repo);
        # any other landing on one, such as the first fill or shifted rows, steps off.
        prev_key = self._current_row_key() if self.row_count else None
        keep_header = bool(prev_key and prev_key.startswith(HEADER_KEY_PREFIX))
        self.clear()
        # clear() keeps auto columns at their widest-ever width; reset them.
        for column in self.columns.values():
            column.content_width = column.label.cell_len
        self._row_caps, self._row_repo, self._repo_color = {}, {}, {}
        self._cell_tooltips, self._snoozed_paths, self._chain_paths = {}, {}, {}
        columns = self._labels()
        ncols = len(columns)
        for repo_name, cache_key, repo_color, tickets_provider, wts in inventory:
            self._repo_color[repo_name] = repo_color
            hkey = self._add_header(
                repo_name, repo_color, ncols, {HEADER_CAP}, hidden=repo_name in parked
            )
            add_worktree_row = partial(
                self._add_worktree_row,
                repo_name=repo_name,
                # One disk pass per repo per refresh; an empty key would glob `__pr-*.json`.
                payloads=load_pr_payloads_by_branch(cache_key) if cache_key else {},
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
            if not snoozed:
                continue
            open_here = repo_name in open_snoozed
            skey = snoozed_row_key(repo_name)
            self.add_row(
                *_snoozed_cells(
                    [_full_label(wt) for wt, _ in snoozed], columns, expanded=open_here
                ),
                key=skey,
            )
            self._row_caps[skey] = frozenset(
                {SNOOZED_CAP, FOLD_CAP} | ({EXPANDED_CAP} if open_here else set())
            )
            self._row_repo[skey] = repo_name
            self._snoozed_paths[repo_name] = [str(wt.path) for wt, _ in snoozed]
            self._row_caps[hkey] = frozenset(
                {HEADER_CAP, FOLD_CAP}
            )  # header also reaches `A`
            if open_here:
                for wt, depth in snoozed:
                    add_worktree_row(wt, depth)
        collapsed = sorted(parked - {name for name, *_ in inventory})
        hidden_start = self.row_count  # cursor skip stops here
        if collapsed:
            self.add_row(
                *_hidden_cells(collapsed, columns, expanded=expanded),
                key=HIDDEN_ROW_KEY,
            )
            self._row_caps[HIDDEN_ROW_KEY] = frozenset(
                {HEADER_CAP, HIDDEN_CAP} | ({EXPANDED_CAP} if expanded else set())
            )
            if expanded:
                for name in collapsed:
                    self._add_header(
                        name, None, ncols, {HEADER_CAP, PARKED_CAP}, hidden=True
                    )
        if self.row_count:
            target = min(saved, self.row_count - 1)
            self.move_cursor(row=target)
            # Step off consecutive group headers so the first render opens on a worktree row.
            key = self._current_row_key()
            while (
                not keep_header
                and key
                and key.startswith(HEADER_KEY_PREFIX)
                and target + 1 < hidden_start
            ):
                target += 1
                self.move_cursor(row=target)
                key = self._current_row_key()
