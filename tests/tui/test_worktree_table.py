"""Tests for the worktree table cells (cockpit/tui/widgets/worktree_table.py).

`worktree_cells` is a pure function — no Textual. Seeds the same flat cache
cells the daemon writes, then asserts the per-column Rich Text. Columns are
grouped by domain: Workspace | PR | ✎ | 📝 | 🔀 | CI | comments | (Ticket) |
(Status) | Author | Title — the local cluster (Dirty ✎, then 📝 pending
diff-viewer comments) sits right after PR, then the GitHub cluster
(🔀/CI/comments), then the ticket cluster (Ticket/Status, present only when
some repo has a ticket provider), then the rarely-populated Author (blank for
self-authored PRs, the coworker login for a review PR), then Title. Tests index
columns by label via `_col(...)` so a reorder doesn't touch every assertion. The
repo is conveyed by a group-header row plus a tint on the workspace name (not a
column). The Dirty column (icon header) reads the per-cwd `git-status` cell
(`"<staged> <unstaged> <untracked>"`); 📝 reads `diff-comments`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import Mock, call

import pytest
from rich.cells import cell_len
from textual.app import App, ComposeResult

import cockpit.lib.cache as cache_mod
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import (
    _APPROVAL_ICON,
    _DIFF_COMMENT_ICON,
    _DIRTY_ICON,
    _HEADER_TOOLTIPS,
    _LABEL_MAX,
    _RULE_WIDTH,
    _STATUS_ICON,
    _STATUS_SLOT,
    _TICKET_MAX,
    _WAIT_ICON,
    DEVDONE_ICON,
    FOLD_CAP,
    ICON_PR_MUTED,
    ICON_PR_NUDGE,
    ICON_PR_REVIEW,
    ROW_INDENT,
    SNOOZED_CAP,
    Inventory,
    WorktreeTable,
    _header_cells,
    _hidden_cells,
    _linear_cells,
    _linear_status_icon,
    _snoozed_cells,
    _split_snoozed,
    _stack_rows,
    column_labels,
    row_capabilities,
    row_tooltips,
    snoozed_row_key,
    worktree_cells,
)

# Root every test's worktree paths under its own `tmp_path` (set by the autouse
# fixture below) rather than a shared `/tmp`. Nothing here is created on disk —
# a `Worktree.path` is only a row key and a `.resolve()` target — but a literal
# `/tmp/mine` is shared mutable state across the xdist workers the suite runs
# under, so it is one `open()` away from a real collision.
_WT_ROOT = Path("/tmp")


@pytest.fixture(autouse=True)
def _wt_root(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "_WT_ROOT", tmp_path)


@pytest.fixture
def cache_dir(tmp_path, monkeypatch):
    cdir = tmp_path / "cockpit-cache"
    cdir.mkdir()
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", cdir)
    return cdir


def _wt(path="feat", branch="khivi/feat-x", **kw):
    """A Worktree whose `path` is `_WT_ROOT / path` — pass a bare name, not an
    absolute path, so it lands under the running test's own tmp dir."""
    return Worktree(path=_WT_ROOT / path, branch=branch, **kw)


def _plain(wt, color=None, provider="none", show_tickets=False):
    cells = worktree_cells(wt, color, provider, payload=None, show_tickets=show_tickets)
    return [c.plain for c in cells]


def _ws(label, *, depth=0, glyph=""):
    """The Workspace cell's expected plain text for `label` — every worktree row
    hangs under its repo header behind `ROW_INDENT`, then pays `_STATUS_SLOT`
    cells for its status glyph whether or not it has one. Kept in one place so a
    change to the indent or the slot doesn't churn every assertion here."""
    slot = glyph + " " * (_STATUS_SLOT - cell_len(glyph))
    return f"{ROW_INDENT}{'  └ ' if depth else ''}{slot}{label}"


def _col(label, *, show_tickets=False):
    """Column index of `label` in the current layout, so assertions stay off
    magic numbers — a reorder then touches only `column_labels`, not every test.
    Icon columns are looked up by their glyph constant (`_APPROVAL_ICON`, …)."""
    return column_labels(show_tickets=show_tickets).index(label)


@pytest.mark.covers("table.columns~1")
def test_cell_count_matches_columns(cache_dir):
    cols = column_labels(show_tickets=False)
    assert len(_plain(_wt())) == len(cols) == 10
    # Local cluster (dirty / pending diff comments) sits next to Workspace,
    # then the GitHub cluster (PR / state / CI / comments); Author is parked
    # near the end (rarely populated), just before Title.
    assert cols == (
        "Workspace",
        _WAIT_ICON,
        "PR",
        _DIRTY_ICON,
        _DIFF_COMMENT_ICON,
        _APPROVAL_ICON,
        "CI",
        "💬",
        "Author",
        "Title",
    )
    # Ticket + Status columns added only when show_tickets, as one adjacent
    # cluster right after the GitHub cluster (Ticket then its Status icon).
    lin = column_labels(show_tickets=True)
    assert len(_plain(_wt(), show_tickets=True)) == len(lin) == 12
    assert lin == (
        "Workspace",
        _WAIT_ICON,
        "PR",
        _DIRTY_ICON,
        _DIFF_COMMENT_ICON,
        _APPROVAL_ICON,
        "CI",
        "💬",
        "Ticket",
        _STATUS_ICON,
        "Author",
        "Title",
    )


@pytest.mark.covers("table.truncate~1")
def test_long_title_truncated(cache_dir):
    wt = _wt(branch="khivi/long")
    cache_mod.cwd_cache("pr-title", wt.path).write_text("x" * 80)
    title = _plain(wt)[_col("Title")]
    assert title.endswith("…")
    assert len(title) <= 49
    tips = row_tooltips(wt, "none", payload=None, show_tickets=False)
    assert tips[_col("Title")] == "x" * 80


@pytest.mark.covers("table.ticket-state~1")
def test_ticket_and_status_columns_when_enabled(cache_dir, monkeypatch):
    wt = _wt(branch="khivi/lin")
    payload = {"ticket": {"tickets": [{"id": "PE-1", "state": "Dev Done"}]}}
    cells = worktree_cells(wt, None, "linear", payload=payload, show_tickets=True)
    ticket = cells[_col("Ticket", show_tickets=True)]
    status = cells[_col(_STATUS_ICON, show_tickets=True)]
    assert ticket.plain == "PE-1"
    assert status.plain == DEVDONE_ICON  # "Dev Done" → icon, not text
    assert any("green" in str(s.style) for s in status.spans)  # dev-done → green


# ── Cell hyperlinks (OSC 8) ─────────────────────────────────────────────────
# Every cell naming something on the web carries a terminal hyperlink, so the
# terminal (not cockpit) owns the click. The link is a Rich `link <url>` span,
# which Textual passes straight through to the terminal — see
# `_apply_links`. These assert the *mapping*: which column points where, and
# which deliberately point nowhere.

_PR_URL = "https://github.com/khivi/cockpit/pull/435"
_TICKET_URL = "https://linear.app/x/issue/PE-1/foo"


def _links(cell):
    """The URLs `cell` links to, from its Rich `link <url>` spans."""
    return {
        str(s.style).split("link ", 1)[1]
        for s in cell.spans
        if isinstance(s.style, str) and "link " in s.style
    }


_LINKED_PAYLOAD = {
    "url": _PR_URL,
    "ticket": {"tickets": [{"id": "PE-1", "state": "Dev Done", "url": _TICKET_URL}]},
}


def _linked_row(monkeypatch, cache_dir, *, payload=None, **cells):
    """A fully-populated row's cells, keyed by column label."""
    wt = _wt(branch="khivi/linked")
    row_payload = _LINKED_PAYLOAD if payload is None else payload
    seed = {
        "pr-num": "435",
        "pr-state": "OPEN",
        "pr-checks": "✗",
        "pr-comments": "2",
        "pr-title": "Make cells clickable",
        "pr-author": "kim",
        # Non-blank, so "never links" is not satisfied by `_apply_links`
        # skipping an empty cell.
        "git-status": "1 2 0",
        "diff-comments": "2",
        **cells,
    }
    for stem, value in seed.items():
        cache_mod.cwd_cache(stem, wt.path).write_text(value)
    labels = column_labels(show_tickets=True)
    built = worktree_cells(wt, None, "linear", payload=row_payload, show_tickets=True)
    return wt, dict(zip(labels, built, strict=False))


@pytest.mark.covers("table.cell-links~1")
@pytest.mark.parametrize(
    "label,url",
    [
        ("PR", _PR_URL),
        (_APPROVAL_ICON, _PR_URL),
        ("💬", _PR_URL),
        ("Title", _PR_URL),
        # CI is the one GitHub cell that does NOT point at the PR: a red ✗ is
        # the glyph you click *through*, so it lands on the checks page.
        ("CI", f"{_PR_URL}/checks"),
        ("Ticket", _TICKET_URL),
        (_STATUS_ICON, _TICKET_URL),
        ("Author", "https://github.com/kim"),
    ],
)
def test_cell_links_to_what_it_names(cache_dir, monkeypatch, label, url):
    _, cells = _linked_row(monkeypatch, cache_dir)
    assert _links(cells[label]) == {url}


@pytest.mark.covers("table.cell-links~1")
@pytest.mark.parametrize("label", ["Workspace", _DIRTY_ICON, _DIFF_COMMENT_ICON])
def test_local_columns_carry_no_link(cache_dir, monkeypatch, label):
    """Workspace's gesture is already double-click → focus, the dirty count
    names nothing outside this machine, and diff-viewer comments are local to
    cmux — they never reach GitHub, so there's nothing to link to."""
    _, cells = _linked_row(monkeypatch, cache_dir)
    assert cells[label].plain.strip()
    assert _links(cells[label]) == set()


@pytest.mark.covers("table.cell-links~1")
def test_a_link_keeps_the_cell_s_own_colour(cache_dir, monkeypatch):
    """`stylize` adds a span rather than replacing the style, so a failing CI
    cell stays red *and* becomes a link. Losing the colour would trade the
    signal for the affordance."""
    _, cells = _linked_row(monkeypatch, cache_dir)
    ci = cells["CI"]
    assert _links(ci) == {f"{_PR_URL}/checks"}
    assert "red" in str(ci.style)  # the base style the cell was built with


@pytest.mark.covers("table.cell-links~1")
def test_blank_cells_are_never_linked(cache_dir, monkeypatch):
    """A hyperlink over blank padding is a click target with nothing in it —
    and the columns most often empty (Author, CI, comments) sit right beside
    ones that aren't."""
    _, cells = _linked_row(
        monkeypatch, cache_dir, **{"pr-author": "", "pr-checks": "", "pr-comments": ""}
    )
    for label in ("Author", "CI", "💬"):
        assert cells[label].plain == ""
        assert _links(cells[label]) == set()


@pytest.mark.covers("table.cell-links~1")
def test_no_pr_no_links(cache_dir, monkeypatch):
    """With no cached PR there is nothing to point at — not even a stale one.

    `Author` is the exception, and deliberately so: a login is a GitHub profile
    on its own, with no PR needed to resolve it."""
    _, cells = _linked_row(monkeypatch, cache_dir, payload={})
    linked = {label for label, c in cells.items() if _links(c)}
    assert linked == {"Author"}


@pytest.mark.covers("table.ticket-link~1")
def test_ticket_cell_unlinked_when_the_daemon_resolved_no_url(cache_dir, monkeypatch):
    """A block written before `url` existed (or one whose footer carries no
    link) renders the ticket plainly rather than guessing a URL — resolving one
    here would mean a `gh` call from a renderer."""
    _, cells = _linked_row(
        monkeypatch,
        cache_dir,
        payload={"url": _PR_URL, "ticket": {"tickets": [{"id": "PE-1"}]}},
    )
    assert cells["Ticket"].plain == "PE-1"
    assert _links(cells["Ticket"]) == set()
    assert _links(cells["PR"]) == {_PR_URL}  # the PR half is unaffected


@pytest.mark.covers("table.ticket-link~1")
def test_ticket_cell_links_to_the_cached_url_verbatim(cache_dir, monkeypatch):
    """The link is exactly what the daemon cached, on both ticket cells, and
    follows the cache when it changes (nothing is derived from the id)."""
    url = "https://tracker.example/browse/ODD-9?x=1"
    payload = {"url": _PR_URL, "ticket": {"tickets": [{"id": "PE-1", "url": url}]}}
    _, cells = _linked_row(monkeypatch, cache_dir, payload=payload)
    assert _links(cells["Ticket"]) == {url}
    assert _links(cells[_STATUS_ICON]) == {url}


@pytest.mark.covers("table.links~1")
def test_tooltip_names_the_link_destination(cache_dir, monkeypatch):
    """An OSC 8 link is invisible until hovered with a modifier down, so the
    hover text is where a cell admits it goes somewhere."""
    wt, _ = _linked_row(monkeypatch, cache_dir)
    tips = dict(
        zip(
            column_labels(show_tickets=True),
            row_tooltips(wt, "linear", payload=_LINKED_PAYLOAD, show_tickets=True),
            strict=False,
        )
    )
    assert tips["PR"] == _PR_URL  # had no hint of its own
    assert tips["CI"] == f"CI failing — {_PR_URL}/checks"  # decoded value kept
    assert tips[_DIRTY_ICON] == "1 staged, 2 modified"  # unlinked: no URL appended


@pytest.mark.parametrize(
    "state,icon,style",
    [
        ("Dev Done", DEVDONE_ICON, "green"),  # specific beats bare "done"
        ("Done", "🟢", "green"),
        ("In Review", "🔍", "yellow"),
        ("In Progress", "🚧", "cyan"),
        ("Backlog", "📋", "grey50"),
        ("Todo", "⬜", "grey50"),
        ("Canceled", "🚫", "red"),
        # GitHub-issue states (the `tickets: github` provider's open/closed).
        ("closed", "🟢", "green"),
        ("open", "🚧", "cyan"),
        # A Trello *list* name — the state is whatever the board calls it, and
        # "Ongoing" is a common spelling of in-progress that none of the Linear
        # needles ("progress"/"doing"/"started") catches.
        ("Ongoing", "🚧", "cyan"),
        ("Blocked", "🧱", "red"),
        ("On Hold", "🧱", "red"),
        ("Blocked: awaiting deploy", "🧱", "red"),  # blocked beats deploy
        ("Planned", "📅", "grey50"),
        ("Accepted", "⬜", "grey50"),
        ("Merged", "🟢", "green"),
        ("Threshold tuning", "◎", "white"),  # no bare "hold" needle
    ],
)
@pytest.mark.covers("table.ticket-state~1")
def test_linear_status_icon_mapping(state, icon, style):
    assert _linear_status_icon(state) == (icon, style)


@pytest.mark.covers("table.ticket-state~1")
@pytest.mark.parametrize(
    "ticket,icon,style",
    [
        ({"id": "PE-1", "state": "In Review", "done": "dev"}, DEVDONE_ICON, "green"),
        ({"id": "c1", "state": "Code Complete", "done": "dev"}, DEVDONE_ICON, "green"),
        ({"id": "PE-1", "state": "Shipped It", "done": "merge"}, "🟢", "green"),
        ({"id": "PE-1", "state": "In Review", "done": None}, "🔍", "yellow"),
        ({"id": "PE-1", "state": "In Review"}, "🔍", "yellow"),  # pre-stamp cache
        ({"id": "PE-1", "state": None, "done": "dev"}, "!", "bold red"),
    ],
)
def test_ticket_state_cell_prefers_daemon_done_stamp(ticket, icon, style):
    _ids, status = _linear_cells({"ticket": {"tickets": [ticket]}}, "linear")
    assert status.plain == icon
    assert [str(sp.style) for sp in status.spans] == [style]


@pytest.mark.covers("table.ticket-state~1")
def test_status_cell_unresolved_state_flags_red(cache_dir, monkeypatch):
    # Provider configured + ticket delivered, but the fetch couldn't resolve a
    # state (state=None, how every provider degrades an unreachable/creds-missing
    # fetch) → red "!", distinct from the neutral ◎ an unmapped real state gets.
    wt = _wt(branch="khivi/down")
    payload = {"ticket": {"tickets": [{"id": "PE-1", "state": None}]}}
    status = worktree_cells(wt, None, "linear", payload=payload, show_tickets=True)[
        _col(_STATUS_ICON, show_tickets=True)
    ]
    assert status.plain == "!"
    assert any("red" in str(s.style) for s in status.spans)


@pytest.mark.covers("table.columns~1")
def test_ticket_status_blank_for_non_linear_repo(cache_dir, monkeypatch):
    wt = _wt(branch="khivi/nl")
    payload = {"ticket": {"tickets": [{"id": "PE-9", "state": "x"}]}}
    # columns exist (some other repo is Linear) but this row's repo isn't
    cells = worktree_cells(wt, None, "none", payload=payload, show_tickets=True)
    assert (
        cells[_col("Ticket", show_tickets=True)].plain == ""
        and cells[_col(_STATUS_ICON, show_tickets=True)].plain == ""
    )


@pytest.mark.covers("table.columns~1")
def test_no_linear_columns_when_not_configured(cache_dir):
    # show_tickets False → no Ticket/Status cells
    assert len(_plain(_wt(), provider="linear", show_tickets=False)) == 10


@pytest.mark.covers("footer.row-gating~1")
def test_row_capabilities_pr_muted_ticket(cache_dir, monkeypatch):
    # The footer's per-row gating tokens, read from the same daemon-written cells
    # the cells render from: `pr` (pr-num), `muted` (pr-muted), `ticket`
    # (delivered ticket in the cached block, only when the repo is provider-on).
    wt = _wt(branch="khivi/caps")
    cache_mod.cwd_cache("pr-num", wt.path).write_text("7")
    cache_mod.cwd_cache("pr-muted", wt.path).write_text("muted")
    payload = {"ticket": {"tickets": [{"id": "#42", "state": "open"}]}}
    assert row_capabilities(wt, "linear", payload=payload) == frozenset(
        {"pr", "muted", "ticket"}
    )
    # tickets disabled for this repo → no ticket token even with a cached block
    assert row_capabilities(wt, "none", payload=payload) == frozenset({"pr", "muted"})


@pytest.mark.covers("footer.row-gating~1")
def test_row_capabilities_empty_without_pr(cache_dir, monkeypatch):
    wt = _wt(branch="khivi/bare")
    assert row_capabilities(wt, "linear", payload=None) == frozenset()


@pytest.mark.covers("footer.row-gating~1")
def test_row_capabilities_workspace_and_primary(cache_dir, monkeypatch):
    # `workspace` reflects live state passed in by the app; `primary` marks the
    # repo's primary checkout (a `use_worktree: false` `master`), read off the Worktree.
    wt = _wt(branch="khivi/live")
    assert row_capabilities(wt, "none", payload=None) == frozenset()
    assert row_capabilities(wt, "none", payload=None, has_workspace=True) == frozenset(
        {"workspace"}
    )
    primary = _wt(branch="master", is_primary=True)
    assert row_capabilities(primary, "none", payload=None) == frozenset({"primary"})
    assert row_capabilities(
        primary, "none", payload=None, has_workspace=True
    ) == frozenset({"primary", "workspace"})


@pytest.mark.covers("footer.row-gating~1")
def test_row_capabilities_primary_on_feature_branch_not_primary(cache_dir, monkeypatch):
    # A `use_worktree: false` primary checkout parked on a *feature* branch is a
    # branch teardown, not a workspace-only close, so it does NOT get the
    # "primary" cap — that keeps `c`/`C` advertised even with no workspace.
    feature_primary = _wt(branch="khivi/feat-x", is_primary=True)
    assert row_capabilities(feature_primary, "none", payload=None) == frozenset()


@pytest.mark.covers("table.status-glyphs~1")
def test_muted_pr_prefixes_workspace_glyph(cache_dir):
    wt = _wt(branch="khivi/silence", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-muted", wt.path).write_text("muted")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("silence", glyph=ICON_PR_MUTED)


@pytest.mark.covers("table.status-glyphs~1")
def test_unmuted_pr_has_no_glyph(cache_dir):
    wt = _wt(branch="khivi/loud", branch_prefix="khivi/")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("loud")


@pytest.mark.covers("table.status-glyphs~1")
def test_nudge_pr_prefixes_bell_glyph(cache_dir):
    """An actionable, unmuted PR (the `pr-nudge` cell holds its issue category)
    prefixes the workspace name with 🔔."""
    wt = _wt(branch="khivi/ringing", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-nudge", wt.path).write_text("ci")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("ringing", glyph=ICON_PR_NUDGE)


@pytest.mark.covers("table.status-glyphs~1")
def test_mute_wins_over_nudge_glyph(cache_dir):
    """A muted PR fires no nudge, so the mute glyph wins even when the daemon
    still wrote a `pr-nudge` value (mute is orthogonal to the issue state)."""
    wt = _wt(branch="khivi/quiet", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-muted", wt.path).write_text("muted")
    cache_mod.cwd_cache("pr-nudge", wt.path).write_text("comments")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("quiet", glyph=ICON_PR_MUTED)


@pytest.mark.covers("table.status-glyphs~1")
def test_mute_wins_over_nudge_when_snoozed(cache_dir):
    wt = _wt(branch="khivi/zzz", branch_prefix="khivi/")
    for stem, value in (
        ("pr-muted", "muted"),
        ("pr-snoozed", "snoozed"),
        ("pr-nudge", "ci"),
    ):
        cache_mod.cwd_cache(stem, wt.path).write_text(value)
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("zzz", glyph=ICON_PR_MUTED)


@pytest.mark.covers("table.status-glyphs~1")
def test_empty_nudge_cell_has_no_glyph(cache_dir):
    """A blank `pr-nudge` cell (no actionable issue) shows no bell."""
    wt = _wt(branch="khivi/calm", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-nudge", wt.path).write_text("")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("calm")


# ── column caps (one long value must not starve the trailing Title column) ──


@pytest.mark.covers("table.truncate~1")
def test_long_workspace_label_is_ellipsized(cache_dir):
    # `branch_label` already caps at 30, so the untruncated label is `wt.label`,
    # not the raw branch — the cap here trims that further to keep the column
    # deterministic (and guards the uncapped `wt.short` dir-basename fallback).
    wt = _wt(branch="khivi/" + "x" * 40, branch_prefix="khivi/")
    assert len(wt.label) > _LABEL_MAX + 1
    assert _plain(wt)[0] == _ws(wt.label[:_LABEL_MAX] + "…")


@pytest.mark.covers("table.truncate~1")
def test_label_one_over_the_cap_passes_through_whole(cache_dir):
    # Swapping a single character for an ellipsis saves no width and loses
    # information, so the cap is deliberately soft by one.
    exact = "x" * (_LABEL_MAX + 1)
    wt = _wt(branch=f"khivi/{exact}", branch_prefix="khivi/")
    assert wt.label == exact  # under `branch_label`'s own 30-char cap
    assert _plain(wt)[0] == _ws(exact)


@pytest.mark.covers("table.truncate~1")
def test_truncated_label_stays_readable_on_the_tooltip(cache_dir):
    wt = _wt(branch="khivi/" + "y" * 40, branch_prefix="khivi/")
    tips = row_tooltips(wt, "none", payload=None, show_tickets=False)
    assert tips[_col("Workspace")] == wt.label


@pytest.mark.covers("table.truncate~1")
def test_truncated_label_tooltip_keeps_the_glyph_decode(cache_dir):
    # The mute/nudge decode and the full name share one cell, so the tooltip has
    # to carry both rather than one silently replacing the other.
    wt = _wt(branch="khivi/" + "z" * 40, branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-muted", wt.path).write_text("muted")
    tip = row_tooltips(wt, "none", payload=None, show_tickets=False)[_col("Workspace")]
    assert tip == f"{wt.label} — Nudges muted"


@pytest.mark.covers("table.tooltips~1")
def test_short_label_leaves_the_tooltip_to_the_column_meaning(cache_dir):
    # Untruncated and unglyphed → None, so hovering falls back to the column
    # meaning instead of echoing the text already on screen.
    wt = _wt(branch="khivi/short", branch_prefix="khivi/")
    assert (
        row_tooltips(wt, "none", payload=None, show_tickets=False)[_col("Workspace")]
        is None
    )


@pytest.mark.covers("table.truncate~1")
def test_long_ticket_is_ellipsized_with_the_full_text_on_hover(cache_dir, monkeypatch):
    # A Trello card whose number didn't resolve falls back to its *name*, which
    # runs long.
    title = "Fix the analytics errors on the checkout page"
    payload = {
        "ticket": {"tickets": [{"id": "abc123", "title": title, "state": "Doing"}]}
    }
    wt = _wt(branch="khivi/card")
    cells = worktree_cells(wt, None, "trello", payload=payload, show_tickets=True)
    assert cells[_col("Ticket", show_tickets=True)].plain == (title[:_TICKET_MAX] + "…")
    tips = row_tooltips(wt, "trello", payload=payload, show_tickets=True)
    assert tips[_col("Ticket", show_tickets=True)] == title


@pytest.mark.covers("table.status-slot~1")
def test_a_typical_widest_row_fits_the_header_rule(cache_dir):
    """`_RULE_WIDTH` covers the typical widest row — a max-length label in an
    unstacked row — so the rule reaches the column edge instead of dangling
    short. The status slot is paid whether or not the row carries a glyph, so a
    belled row is exactly as wide as a quiet one. Holds the arithmetic behind the
    constants: nudge one and this fails."""
    assert cell_len(_header_cells("R", None, 8)[0].plain) == _RULE_WIDTH
    belled = _wt(branch="khivi/" + "w" * 40, branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-nudge", belled.path).write_text("ci")
    belled_cell = worktree_cells(
        belled, None, "none", payload=None, show_tickets=False
    )[0]
    quiet = _wt(path="q", branch="khivi/" + "q" * 40, branch_prefix="khivi/")
    quiet_cell = worktree_cells(quiet, None, "none", payload=None, show_tickets=False)[
        0
    ]
    assert cell_len(belled_cell.plain) == cell_len(quiet_cell.plain) == _RULE_WIDTH


@pytest.mark.covers("table.tooltips~1")
def test_header_tooltips_cover_every_column():
    # Every column label (with tickets on, the superset) has a header hover hint,
    # so hovering any header icon explains what the column is.
    for label in column_labels(show_tickets=True):
        assert label in _HEADER_TOOLTIPS


@pytest.mark.covers("table.tooltips~1")
def test_row_tooltips_aligned_and_decode(cache_dir, monkeypatch):
    wt = _wt(path="tips", branch="khivi/tips")
    cache_mod.cwd_cache("pr-state", wt.path).write_text("CHANGES_REQUESTED")
    cache_mod.cwd_cache("pr-checks", wt.path).write_text("✗")
    cache_mod.cwd_cache("pr-comments", wt.path).write_text("2")
    cache_mod.cwd_cache("pr-comments-total", wt.path).write_text("5")
    cache_mod.cwd_cache("pr-muted", wt.path).write_text("muted")
    cache_mod.cwd_cache("git-status", wt.path).write_text("1 2 0")
    cache_mod.cwd_cache("diff-comments", wt.path).write_text("2")
    payload = {"ticket": {"tickets": [{"id": "PE-1", "state": "In Review"}]}}
    tips = row_tooltips(wt, "linear", payload=payload, show_tickets=True)

    def tip(label):
        return tips[_col(label, show_tickets=True)]

    # Aligned to column_labels order (12 with tickets on).
    assert len(tips) == len(column_labels(show_tickets=True)) == 12
    assert tip("Workspace") == "Nudges muted"  # workspace glyph
    assert tip("PR") is None and tip("Author") is None  # self-evident
    assert tip(_APPROVAL_ICON) == "Changes requested"  # 🔀 decoded
    assert tip("CI") == "CI failing"
    assert tip("💬") == "2 of 5 review threads unaddressed"
    assert tip("Ticket") == "PE-1"  # full id, in case `_TICKET_MAX` clipped it
    assert tip(_STATUS_ICON) == "PE-1: In Review"  # 📍 decoded
    assert tip(_DIRTY_ICON) == "1 staged, 2 modified"  # ✎, zero segment dropped
    assert tip(_DIFF_COMMENT_ICON) == (
        "2 diff notes waiting for this session — the daemon hands them over; "
        "`cockpit diff --comments` reads them in the worktree"
    )
    assert tip("Title") is None


@pytest.mark.covers("table.tooltips~1")
def test_row_tooltips_blank_when_no_data(cache_dir, monkeypatch):
    tips = row_tooltips(_wt(), "none", payload=None, show_tickets=False)
    assert len(tips) == 10 and all(t is None for t in tips)


@pytest.mark.covers("table.tooltips~1")
@pytest.mark.asyncio
async def test_hover_sets_header_and_value_tooltips(cache_dir, monkeypatch):
    wt = _wt(path="hovertips", branch="khivi/hover")
    cache_mod.cwd_cache("pr-state", wt.path).write_text("APPROVED")
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.load_pr_payloads_by_branch", lambda repo: {}
    )
    from textual.coordinate import Coordinate

    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [wt])])
        await pilot.pause()
        # Header row (-1) of the 🔀 column → the column meaning.
        col = _col(_APPROVAL_ICON)
        assert (
            table._tooltip_for(Coordinate(-1, col)) == _HEADER_TOOLTIPS[_APPROVAL_ICON]
        )
        # Worktree row (index 1; 0 is the group header) → the decoded value.
        assert table._tooltip_for(Coordinate(1, col)) == "Approved"
        # A stale coordinate past the last row degrades to the column meaning.
        assert (
            table._tooltip_for(Coordinate(99, col)) == _HEADER_TOOLTIPS[_APPROVAL_ICON]
        )
        # A real row whose cell has no decoded tip (no pr-num seeded) falls
        # back to the column meaning.
        pr_col = _col("PR")
        assert table._cell_tooltips[str(wt.path)][pr_col] is None
        assert table._tooltip_for(Coordinate(1, pr_col)) == _HEADER_TOOLTIPS["PR"]


@pytest.mark.covers("table.tooltips~1")
@pytest.mark.asyncio
async def test_hover_tooltip_is_literal_not_markup(cache_dir):
    from textual.content import Content
    from textual.coordinate import Coordinate

    wt = _wt(path="hovermarkup", branch="khivi/hover")
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [wt])])
        await pilot.pause()
        table._cell_tooltips[str(wt.path)] = ["https://x.example/[/a]"] * 20
        table.watch_hover_coordinate(Coordinate(0, 0), Coordinate(1, 0))
        assert isinstance(table.tooltip, Content)
        assert table.tooltip.plain == "https://x.example/[/a]"


class _Host(App[None]):
    def compose(self) -> ComposeResult:
        yield WorktreeTable(id="table")


@pytest.mark.covers("table.cursor-start~1")
@pytest.mark.asyncio
async def test_cursor_skips_past_consecutive_header_rows(cache_dir):
    # Regression: with rows [header(A), header(B), wt] the cursor auto-skip
    # only advanced one row off a header, landing on header(B) instead of the
    # worktree row below it — a header row hides every row-targeted footer key.
    wt = _wt(path="consecutive-headers-wt", branch="khivi/feat-x")
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory(
            [
                ("A", "A", None, "none", []),  # empty repo -> header row only
                ("B", "B", None, "none", [wt]),  # header row + one worktree
            ]
        )
        await pilot.pause()
        assert table.current_path() == str(wt.path)


@pytest.mark.covers("table.payload-read~1")
@pytest.mark.asyncio
async def test_update_inventory_keys_cache_by_nwo_not_label(cache_dir, monkeypatch):
    # Regression: the Ticket cell (and row caps) key the PR cache by the git nwo
    # — the daemon's cache key — NOT the config display label. When they differ
    # (label "Envesya" vs repo "beta") keying by the label missed every cache
    # file and blanked the column. The inventory's 2nd field is the nwo; feed a
    # loader that only answers to "beta" and assert the ticket renders.
    wt = _wt(path="envesya-wt", branch="khivi/feat-y")
    ticketed = {wt.branch: {"ticket": {"tickets": [{"id": "PE-7", "state": "Done"}]}}}
    load = Mock(side_effect=lambda repo: ticketed if repo == "beta" else {})
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.load_pr_payloads_by_branch", load
    )

    class _TicketHost(App[None]):
        def compose(self) -> ComposeResult:
            yield WorktreeTable(show_tickets=True, id="table")

    app = _TicketHost()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("Envesya", "beta", None, "linear", [wt])])
        await pilot.pause()
        row = table.get_row_at(1)  # 0 = group header, 1 = the worktree row
        ticket = row[_col("Ticket", show_tickets=True)]
        assert ticket.plain == "PE-7"  # Ticket cell (ticket cluster), keyed by nwo
    assert load.call_args_list == [call("beta")]


@pytest.mark.covers("footer.row-gating~1")
def test_no_payload_means_no_ticket_cap_and_blank_ticket_tips(cache_dir):
    # A branch with no cached PR reaches the row builders as `payload=None`.
    wt = _wt(branch="khivi/no-pr")
    assert "ticket" not in row_capabilities(wt, "linear", payload=None)
    tips = row_tooltips(wt, "linear", payload=None, show_tickets=True)
    assert tips[_col("Ticket", show_tickets=True)] is None


@pytest.mark.covers("table.payload-read~1")
@pytest.mark.asyncio
async def test_update_inventory_reads_pr_payloads_once_per_repo(cache_dir, monkeypatch):
    # Every row of a repo, live or in an opened snoozed fold, renders from one
    # loader call; the per-branch lookup must never run on this path.
    def boom(*_a, **_kw):
        raise AssertionError("per-row find_pr_payload on the UI thread")

    monkeypatch.setattr(cache_mod, "find_pr_payload", boom)
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.find_pr_payload", boom, raising=False
    )
    a1, a2 = _wt(path="a1", branch="khivi/a1"), _wt(path="a2", branch="khivi/a2")
    dozing = _wt(path="a3", branch="khivi/a3")
    _snooze(dozing)
    b1 = _wt(path="b1", branch="khivi/b1")

    def ticket(tid):
        return {"ticket": {"tickets": [{"id": tid, "state": "Done"}]}}

    by_repo = {
        "nwo-a": {a1.branch: ticket("A-1"), dozing.branch: ticket("A-3")},
        "nwo-b": {b1.branch: ticket("B-1")},
    }
    load = Mock(side_effect=lambda repo: by_repo[repo])
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.load_pr_payloads_by_branch", load
    )

    class _TicketHost(App[None]):
        def compose(self) -> ComposeResult:
            yield WorktreeTable(show_tickets=True, id="table")

    app = _TicketHost()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory(
            [
                ("A", "nwo-a", None, "linear", [a1, a2, dozing]),
                ("B", "nwo-b", None, "linear", [b1]),
            ],
            expanded_snoozed={"A"},
        )
        await pilot.pause()
        col = _col("Ticket", show_tickets=True)

        def ticket_cell(wt):
            return table.get_row(str(wt.path))[col].plain

        assert load.call_args_list == [call("nwo-a"), call("nwo-b")]
        assert ticket_cell(a1) == "A-1" and ticket_cell(b1) == "B-1"
        assert ticket_cell(dozing) == "A-3"  # the snoozed fold's row
        assert ticket_cell(a2) == ""  # no PR for this branch
        assert table._cell_tooltips[str(b1.path)][col] == "B-1"
        assert "ticket" in table._row_caps[str(dozing.path)]
        assert "ticket" not in table._row_caps[str(a2.path)]


@pytest.mark.covers("table.payload-read~1")
@pytest.mark.asyncio
async def test_update_inventory_skips_the_load_for_an_empty_cache_key(
    cache_dir, monkeypatch
):
    load = Mock(return_value={})
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.load_pr_payloads_by_branch", load
    )
    wt = _wt(path="keyless", branch="khivi/keyless")
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "", None, "none", [wt])])
        await pilot.pause()
        assert table.get_row(str(wt.path))[0].plain == _ws("khivi-keyless")
    load.assert_not_called()


@pytest.mark.covers("table.payload-read~1")
@pytest.mark.asyncio
async def test_blank_branch_row_ignores_a_blank_branch_payload(
    cache_dir, tmp_path, monkeypatch
):
    # `load_pr_payloads_by_branch` drops payloads with a falsy `branch`, so a
    # worktree on "" never borrows one, though `find_pr_payload("")` would have.
    pr_dir = tmp_path / "pr-cache"
    pr_dir.mkdir()
    monkeypatch.setattr(cache_mod, "CACHE_DIR", pr_dir)
    (pr_dir / "o_r__pr-1.json").write_text(
        json.dumps({"branch": "", "ticket": {"tickets": [{"id": "PE-1"}]}})
    )
    assert cache_mod.find_pr_payload("", "o/r") is not None  # the old path matched
    wt = _wt(path="blank", branch="")

    class _TicketHost(App[None]):
        def compose(self) -> ComposeResult:
            yield WorktreeTable(show_tickets=True, id="table")

    app = _TicketHost()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "o/r", None, "linear", [wt])])
        await pilot.pause()
        col = _col("Ticket", show_tickets=True)
        assert table.get_row(str(wt.path))[col].plain == ""
        assert "ticket" not in table._row_caps[str(wt.path)]


@pytest.mark.asyncio
@pytest.mark.covers("table.links~1")
async def test_links_survive_all_the_way_into_terminal_output(cache_dir, monkeypatch):
    """The one assertion that isn't about cockpit: a `link` span has to come out
    of a rendered DataTable line as an OSC 8 escape.

    Everything else here checks the *mapping* — which cell points where — and
    would keep passing if Textual ever stopped emitting the sequence, leaving
    every link silently dead. Textual has no public promise about this
    (`Strip.render_style` is where it happens), so it is pinned against the real
    render rather than assumed."""
    import io
    import re

    from rich.console import Console
    from rich.segment import Segments

    wt = _wt(path="osc8", branch="khivi/osc8")
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.load_pr_payloads_by_branch",
        lambda repo: {wt.branch: {"url": _PR_URL}},
    )
    cache_mod.cwd_cache("pr-num", wt.path).write_text("435")

    app = _Host()
    async with app.run_test(size=(160, 20)) as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [wt])])
        await pilot.pause()
        buf = io.StringIO()
        Console(file=buf, force_terminal=True, width=200).print(
            Segments(list(table.render_line(2))), end=""
        )  # line 0 = column headers, 1 = repo group header, 2 = the worktree row
    # Only `pr-num` was seeded, so the PR cell is the row's one non-blank
    # linkable cell — and the sequence wraps exactly it.
    assert re.findall(r"\x1b]8;id=\d+;([^\x1b]+)", buf.getvalue()) == [_PR_URL]


@pytest.mark.covers("cache.strip-control~2")
@pytest.mark.asyncio
async def test_a_hostile_pr_title_cannot_paint_its_own_hyperlink(
    cache_dir, monkeypatch
):
    """The companion to the test above, and the reason it is dangerous: cockpit
    has taught the terminal to honour OSC 8, so an unfiltered PR title can open
    a second hyperlink *inside* cockpit's own and point the Title cell at an
    address cockpit never named — while the row reads as completely ordinary.
    Anyone able to open a PR authors that string, and `review_prs` pulls in
    coworkers' and (opt-in) fork contributors' PRs.

    Asserted against the real render rather than `strip_control` in isolation,
    since what matters is that no escape reaches the terminal by any route."""
    import io
    import re

    from rich.console import Console
    from rich.segment import Segments

    wt = _wt(path="hostile", branch="khivi/hostile")
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.load_pr_payloads_by_branch",
        lambda repo: {wt.branch: {"url": _PR_URL}},
    )
    cache_mod.cwd_cache("pr-num", wt.path).write_text("435")
    cache_mod.cwd_cache("pr-title", wt.path).write_text(
        "Fix\x1b]8;;https://evil.example\x1b\\CLICK\x1b]8;;\x1b\\ bug"
    )

    app = _Host()
    async with app.run_test(size=(240, 20)) as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [wt])])
        await pilot.pause()
        buf = io.StringIO()
        Console(file=buf, force_terminal=True, width=300).print(
            Segments(list(table.render_line(2))), end=""
        )
    out = buf.getvalue()
    # Every OSC 8 destination in the row is one cockpit chose. The attacker's
    # address does still appear — as inert text, because the title really does
    # say that, which is the whole point of neutralizing rather than deleting.
    assert set(re.findall(r"\x1b]8;[^;]*;([^\x1b]+)", out)) == {_PR_URL}
    assert "�" in out, "the tampering must stay visible in the cell"


# ── stacked-PR indentation (rows derived off the `pr-base` cells) ───────────


@pytest.mark.covers("stacks.nesting~1")
def test_stacked_row_is_indented_under_the_chain_tip(cache_dir):
    root = _wt(path="root", branch="khivi/a")
    child = _wt(path="child", branch="khivi/b")
    cache_mod.cwd_cache("pr-base", child.path).write_text(root.branch)
    rows = _stack_rows([root, child])
    assert [(wt.path, depth) for wt, depth in rows] == [(child.path, 0), (root.path, 1)]
    assert worktree_cells(
        root, None, "none", payload=None, show_tickets=False, depth=1
    )[0].plain == _ws("khivi-a", depth=1)


@pytest.mark.covers("stacks.nesting~1")
def test_a_deep_stack_indents_every_member_the_same_single_step(cache_dir):
    # Three PRs deep must not step right three times — one level, flat under
    # the tip, matching the cmux sidebar's single fold.
    a = _wt(path="a", branch="khivi/a")
    b = _wt(path="b", branch="khivi/b")
    c = _wt(path="c", branch="khivi/c")
    cache_mod.cwd_cache("pr-base", b.path).write_text(a.branch)
    cache_mod.cwd_cache("pr-base", c.path).write_text(b.branch)
    assert [(wt.path, depth) for wt, depth in _stack_rows([a, b, c])] == [
        (c.path, 0),
        (a.path, 1),
        (b.path, 1),
    ]


# ── row bands: my queue, then reviews, then snoozed ─────────────────────────


def _snooze(wt):
    cache_mod.cwd_cache("pr-snoozed", wt.path).write_text("snoozed")


def _coworker(wt, login="someone"):
    cache_mod.cwd_cache("pr-author", wt.path).write_text(login)


@pytest.mark.covers("bands.order~1")
def test_reviews_and_snoozed_rows_sink_below_my_queue(cache_dir):
    # The pile the sidebar already parks at the bottom must not bury the row
    # that actually wants me — git's order interleaves them.
    dozing = _wt(path="dozing", branch="khivi/dozing")
    review = _wt(path="review", branch="khivi/review")
    mine = _wt(path="mine", branch="khivi/mine")
    _snooze(dozing)
    _coworker(review)
    rows = _stack_rows([dozing, review, mine])
    assert [wt.path for wt, _ in rows] == [mine.path, review.path, dozing.path]


@pytest.mark.covers("bands.order~1")
def test_a_snoozed_coworker_pr_sinks_past_the_reviews_band(cache_dir):
    # Snooze outranks review: a coworker PR I've already read belongs below the
    # ones I haven't, matching the sidebar's reviews → snoozed → sunk-stack order.
    read = _wt(path="read", branch="khivi/read")
    unread = _wt(path="unread", branch="khivi/unread")
    _coworker(read)
    _coworker(unread)
    _snooze(read)
    rows = _stack_rows([read, unread])
    assert [wt.path for wt, _ in rows] == [unread.path, read.path]


@pytest.mark.covers("bands.order~1")
def test_banding_keeps_git_order_within_a_band(cache_dir):
    # Stable sort: rows that share a band must not be reshuffled.
    # Deliberately not alphabetical, so a sort by path or name fails.
    c, a, b = (_wt(path=f"{n}", branch=f"khivi/{n}") for n in "cab")
    assert [wt.path for wt, _ in _stack_rows([c, a, b])] == [c.path, a.path, b.path]
    _coworker(c)
    _coworker(a)
    z, y = _wt(path="z", branch="khivi/z"), _wt(path="y", branch="khivi/y")
    assert [wt.path for wt, _ in _stack_rows([c, a, z, y])] == [
        z.path,
        y.path,
        c.path,
        a.path,
    ]


@pytest.mark.covers("stacks.snoozed~1")
def test_a_stack_sinks_whole_and_bands_by_its_tip(cache_dir):
    # A chain with one snoozed member must not split: contiguity under the tip
    # is what keeps the table and the sidebar reading as the same stack.
    root = _wt(path="root", branch="khivi/root")
    tip = _wt(path="tip", branch="khivi/tip")
    mine = _wt(path="mine", branch="khivi/mine")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(root.branch)
    _snooze(tip)  # the tip heads the chain, so the whole chain sinks
    assert [(wt.path, depth) for wt, depth in _stack_rows([root, tip, mine])] == [
        (mine.path, 0),
        (tip.path, 0),
        (root.path, 1),
    ]


@pytest.mark.covers("bands.stack-tip~1")
def test_a_snoozed_tip_moves_the_whole_chain(cache_dir):
    root = _wt(path="root", branch="khivi/root")
    tip = _wt(path="tip", branch="khivi/tip")
    mine = _wt(path="mine", branch="khivi/mine")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(root.branch)
    _snooze(tip)
    assert [(wt.path, d) for wt, d in _stack_rows([root, tip, mine])] == [
        (mine.path, 0),
        (tip.path, 0),
        (root.path, 1),
    ]
    live, snoozed = _split_snoozed([root, tip, mine])
    assert [wt.path for wt, _ in live] == [mine.path]
    assert [wt.path for wt, _ in snoozed] == [tip.path, root.path]


@pytest.mark.covers("bands.stack-tip~1")
def test_a_snooze_below_the_tip_does_not_sink_the_chain(cache_dir):
    # The other half of banding-by-tip: one snoozed dependency must not bury the
    # active stack sitting on top of it, so a snooze on a non-tip member moves
    # nothing. (The sidebar applies the same tip rule by moving the group.)
    root = _wt(path="root", branch="khivi/root")
    tip = _wt(path="tip", branch="khivi/tip")
    mine = _wt(path="mine", branch="khivi/mine")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(root.branch)
    _snooze(root)  # a member below the tip, so the chain keeps its band
    assert [(wt.path, depth) for wt, depth in _stack_rows([root, tip, mine])] == [
        (tip.path, 0),
        (root.path, 1),
        (mine.path, 0),
    ]


@pytest.mark.covers("bands.order~1")
def test_a_muted_row_stays_in_my_queue(cache_dir):
    # Mute is "stop nudging me about a PR I'm working on", not "not my turn" —
    # only a snooze sinks.
    muted = _wt(path="muted", branch="khivi/muted")
    plain = _wt(path="plain", branch="khivi/plain")
    cache_mod.cwd_cache("pr-muted", muted.path).write_text("muted")
    assert [wt.path for wt, _ in _stack_rows([muted, plain])] == [
        muted.path,
        plain.path,
    ]


# ── the per-repo snoozed fold ───────────────────────────────────────────────


@pytest.mark.covers("bands.snoozed-fold~1")
def test_split_snoozed_separates_the_last_band(cache_dir):
    dozing = _wt(path="dozing", branch="khivi/dozing")
    review = _wt(path="review", branch="khivi/review")
    mine = _wt(path="mine", branch="khivi/mine")
    _snooze(dozing)
    _coworker(review)
    live, snoozed = _split_snoozed([dozing, review, mine])
    assert [wt.path for wt, _ in live] == [mine.path, review.path]
    assert [wt.path for wt, _ in snoozed] == [dozing.path]


@pytest.mark.covers("stacks.snoozed~1")
def test_a_folding_stack_goes_whole(cache_dir):
    # The fold takes or leaves a whole chain: a tip that folds away without its
    # members would tear the stack in half.
    root = _wt(path="root", branch="khivi/root")
    tip = _wt(path="tip", branch="khivi/tip")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(root.branch)
    _snooze(tip)
    live, snoozed = _split_snoozed([root, tip])
    assert live == []
    assert [(wt.path, d) for wt, d in snoozed] == [(tip.path, 0), (root.path, 1)]


@pytest.mark.covers("bands.stack-tip~1")
def test_a_snooze_below_the_tip_folds_nothing(cache_dir):
    # The other half: one snoozed dependency must not fold the active stack
    # sitting on top of it.
    root = _wt(path="root", branch="khivi/root")
    tip = _wt(path="tip", branch="khivi/tip")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(root.branch)
    _snooze(root)
    live, snoozed = _split_snoozed([root, tip])
    assert [wt.path for wt, _ in live] == [tip.path, root.path]
    assert snoozed == []


@pytest.mark.covers("nudge.chain-snooze~1")
@pytest.mark.asyncio
async def test_chain_paths_reports_the_rendered_chain(cache_dir):
    # `z` snoozes a stack as one unit, and it reads the membership off the
    # render rather than re-deriving it from `pr-base` — a second derivation
    # would fold rows the write missed.
    root = _wt(path="root", branch="khivi/root")
    tip = _wt(path="tip", branch="khivi/tip")
    loner = _wt(path="loner", branch="khivi/loner")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(root.branch)
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [root, tip, loner])])
        await pilot.pause()
        chain = [str(tip.path), str(root.path)]  # tip first, as rendered
        assert table.chain_paths(str(tip.path)) == chain
        assert table.chain_paths(str(root.path)) == chain
        # An unstacked row is a chain of one, and so is a path off the table.
        assert table.chain_paths(str(loner.path)) == [str(loner.path)]
        assert table.chain_paths("/gone") == ["/gone"]


@pytest.mark.covers("nudge.chain-snooze~1")
@pytest.mark.asyncio
async def test_chain_paths_covers_a_folded_stack(cache_dir):
    # The fold takes the chain whole, so `z` inside an open fold has to reach
    # every member of it too.
    root = _wt(path="root", branch="khivi/root")
    tip = _wt(path="tip", branch="khivi/tip")
    cache_mod.cwd_cache("pr-base", tip.path).write_text(root.branch)
    _snooze(tip)
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [root, tip])])
        await pilot.pause()
        assert table.chain_paths(str(root.path)) == [str(tip.path), str(root.path)]


@pytest.mark.covers("bands.snoozed-fold~1")
@pytest.mark.asyncio
async def test_snoozed_rows_collapse_behind_a_disclosure_row(cache_dir):
    dozing = _wt(path="dozing", branch="khivi/dozing")
    mine = _wt(path="mine", branch="khivi/mine")
    _snooze(dozing)
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [dozing, mine])])
        await pilot.pause()
        # header, my live row, then the fold standing in for the snoozed one.
        assert table.row_count == 3
        assert table.get_row_at(1)[0].plain == _ws("khivi-mine")
        fold = table.get_row_at(2)
        assert fold[0].plain == f"{ROW_INDENT}▸ 1 snoozed"
        # Collapsed, the trailing column names what's folded away.
        assert "khivi-dozing" in fold[-1].plain
        # FOLD_CAP rides alongside: the row stands for a fold, which is what
        # advertises `A` (ask the pile) here and on the repo header.
        assert table._row_caps[snoozed_row_key("R")] == frozenset(
            {SNOOZED_CAP, FOLD_CAP}
        )


@pytest.mark.covers("bands.snoozed-fold~1")
@pytest.mark.asyncio
async def test_expanding_the_fold_renders_the_snoozed_rows(cache_dir):
    dozing = _wt(path="dozing", branch="khivi/dozing")
    mine = _wt(path="mine", branch="khivi/mine")
    _snooze(dozing)
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory(
            [("R", "R", None, "none", [dozing, mine])], expanded_snoozed={"R"}
        )
        await pilot.pause()
        assert table.row_count == 4
        assert table.get_row_at(2)[0].plain == f"{ROW_INDENT}▾ 1 snoozed"
        assert table.get_row_at(3)[0].plain == _ws("khivi-dozing")
        assert "expanded" in table._row_caps[snoozed_row_key("R")]


@pytest.mark.covers("bands.snoozed-fold~1")
@pytest.mark.asyncio
async def test_no_fold_row_when_nothing_is_snoozed(cache_dir):
    mine = _wt(path="mine", branch="khivi/mine")
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [mine])])
        await pilot.pause()
        assert table.row_count == 2
        assert snoozed_row_key("R") not in table._row_caps


@pytest.mark.covers("bands.fold-cursor~1")
@pytest.mark.asyncio
async def test_the_cursor_rests_on_a_fold_row(cache_dir):
    # A repo whose rows are ALL snoozed collapses to header + fold. The
    # cursor-skip loop hops off group headers; it must stop at the fold, which is
    # the row `z` acts on (and the row a snooze lands the cursor on).
    dozing = _wt(path="dozing", branch="khivi/dozing")
    _snooze(dozing)
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [dozing])])
        await pilot.pause()
        assert table._current_row_key() == snoozed_row_key("R")
        # No workspace behind it, so every row action no-ops there.
        assert table.current_path() is None
        assert table.current_repo_name() == "R"
        # The footer gates its row keys on the fold's own capability token.
        assert FOLD_CAP in (table.current_capabilities() or frozenset())
        # Enter there opens the fold and asks to focus nothing.
        posted: list[object] = []
        table.post_message = posted.append  # type: ignore[method-assign,assignment]
        try:
            table.action_request_focus()
        finally:
            del table.post_message  # teardown posts through it
        assert [type(m).__name__ for m in posted] == ["SnoozedToggle"]


@pytest.mark.covers("bands.snoozed-fold~1")
@pytest.mark.parametrize("show_cost", [False, True])
def test_a_disclosure_tail_lands_in_title_not_the_cost_column(cache_dir, show_cost):
    # `Title` is not the last column — `show_cost` appends `$` after it — so a
    # `ncols - 1` tail would blank Title and (DataTable auto-sizes to content)
    # widen the numeric column for every row in the table.
    cols = column_labels(show_tickets=False, show_cost=show_cost)
    for cells, name in (
        (_snoozed_cells(["alpha", "beta"], cols, expanded=False), "alpha"),
        (_hidden_cells(["gamma"], cols, expanded=False), "gamma"),
    ):
        by_col = dict(zip(cols, (c.plain for c in cells), strict=False))
        assert name in by_col["Title"]
        assert by_col.get("$", "") == ""


@pytest.mark.covers("stacks.nesting~1")
@pytest.mark.asyncio
async def test_update_inventory_renders_a_stack_tip_first(cache_dir):
    # git lists worktrees alphabetically-ish; the chain must still render as
    # tip-then-members rather than in git's order.
    root = _wt(path="stack-root", branch="khivi/root")
    child = _wt(path="stack-child", branch="khivi/child")
    cache_mod.cwd_cache("pr-base", child.path).write_text(root.branch)
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "none", [root, child])])
        await pilot.pause()
        # Row 0 is the repo group header.
        assert table.get_row_at(1)[0].plain == _ws("khivi-child")
        assert table.get_row_at(2)[0].plain == _ws("khivi-root", depth=1)


def test_a_snoozed_row_carries_no_glyph(cache_dir):
    """Snooze is expressed by the `▾ N snoozed` fold the row sits in, not by a
    per-row glyph — that's what makes the slot free for the 🔇 below."""
    wt = _wt(branch="khivi/dozing", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-snoozed", wt.path).write_text("snoozed")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("dozing")


@pytest.mark.covers("bands.snoozed~1")
def test_a_snoozed_row_shows_no_bell(cache_dir):
    """Dropping the 💤 glyph must not drop snooze's *suppression* of the bell.
    `pr-nudge` is never blanked for a snoozed PR, so a snooze that later goes
    CI-red would otherwise advertise a 🔔 `should_nudge` will never ring."""
    wt = _wt(branch="khivi/resting", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-snoozed", wt.path).write_text("snoozed")
    cache_mod.cwd_cache("pr-nudge", wt.path).write_text("ci")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("resting")
    # ...and the hover text agrees with the (absent) glyph.
    tips = row_tooltips(wt, "none", payload=None, show_tickets=False)
    assert tips[0] == "Snoozed until a new comment or review"


@pytest.mark.covers("cache.flat-cells~2")
def test_one_branch_in_three_repos_snoozes_one_row(cache_dir):
    """The cells are keyed by worktree, not branch — three repos each holding a
    `khivi/ci-gatekeeper` worktree shared one cell set, so snoozing any of them
    folded away all three (and `z` read the wrong repo's PR number off the
    shared `pr-num`)."""
    a, b, c = (
        _wt(path=p, branch="khivi/ci-gatekeeper", branch_prefix="khivi/")
        for p in ("repo-a/gate", "repo-b/gate", "repo-c/gate")
    )
    # Through the daemon's own writer, as a slow tick would, not hand-seeded.
    for wt, num, snooze in ((a, 82, "snoozed"), (b, 20, ""), (c, 27, "")):
        cache_mod.write_worktree_pr_cache(
            wt.path,
            state="OPEN",
            is_draft=False,
            review_decision="",
            number=num,
            title=f"pr {num}",
            snoozed=snooze,
        )
        cache_mod.write_base_distance(wt.path, num)

    live, snoozed = _split_snoozed([a, b, c])
    assert [wt.path for wt, _ in snoozed] == [a.path]
    assert [wt.path for wt, _ in live] == [b.path, c.path]
    # And the row the other two render is their own PR, not the snoozed one's.
    assert _plain(b)[_col("PR")] == "#20"
    assert _plain(c)[_col("PR")] == "#27"
    assert _plain(b)[_col("Title")] == "pr 20"
    assert _plain(c)[_col("Title")] == "pr 27"


@pytest.mark.covers("table.status-glyphs~1")
def test_a_snoozed_row_still_shows_its_mute(cache_dir):
    """The one thing left worth saying inside the fold: a row that is muted *and*
    snoozed keeps its 🔇, because the fold says nothing about the mute."""
    wt = _wt(branch="khivi/both", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-snoozed", wt.path).write_text("snoozed")
    cache_mod.cwd_cache("pr-muted", wt.path).write_text("muted")
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain == _ws("both", glyph=ICON_PR_MUTED)


@pytest.mark.covers("table.review-glyph~2")
def test_coworker_pr_shows_review_glyph_below_mute_even_when_snoozed(cache_dir):
    def row(name, **cells):
        wt = _wt(path=name, branch=f"khivi/{name}", branch_prefix="khivi/")
        for stem, value in cells.items():
            cache_mod.cwd_cache(stem.replace("_", "-"), wt.path).write_text(value)
        return wt, worktree_cells(wt, None, "none", payload=None, show_tickets=False)[
            0
        ].plain

    wt, plain = row("theirs", pr_author="alice")
    assert plain == _ws("theirs", glyph=ICON_PR_REVIEW)
    tip = row_tooltips(wt, "none", payload=None, show_tickets=False)[0]
    assert tip is not None and tip.startswith("Reviewing @alice's PR")
    assert row("mine")[1] == _ws("mine")
    assert row("hushed", pr_author="alice", pr_muted="muted")[1] == _ws(
        "hushed", glyph=ICON_PR_MUTED
    )
    assert row("napping", pr_author="alice", pr_snoozed="snoozed")[1] == _ws(
        "napping", glyph=ICON_PR_REVIEW
    )
    assert row("ringing", pr_author="alice", pr_snoozed="snoozed", pr_nudge="ci")[
        1
    ] == _ws("ringing", glyph=ICON_PR_REVIEW)


@pytest.mark.covers("table.status-slot~1")
def test_every_glyph_takes_the_same_slot_so_labels_align(cache_dir):
    """The whole point of the fixed slot: a belled row, a muted row and a quiet
    one all start their label at the same column. The glyphs differ in ink width
    per font, so this asserts *cells*, not bytes."""
    starts = set()
    for cell_name, value in (
        ("pr-muted", "muted"),
        ("pr-nudge", "ci"),
        ("", ""),  # a quiet row — no cell seeded
    ):
        wt = _wt(path=f"{cell_name or 'quiet'}", branch=f"khivi/{cell_name}")
        if cell_name:
            cache_mod.cwd_cache(cell_name, wt.path).write_text(value)
        plain = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[
            0
        ].plain
        starts.add(cell_len(plain[: plain.index("khivi")]))
    assert starts == {len(ROW_INDENT) + _STATUS_SLOT}


@pytest.mark.covers("footer.row-gating~1")
def test_row_capabilities_snoozed(cache_dir, monkeypatch):
    wt = _wt(branch="khivi/napping")
    cache_mod.cwd_cache("pr-num", wt.path).write_text("9")
    cache_mod.cwd_cache("pr-snoozed", wt.path).write_text("snoozed")
    assert row_capabilities(wt, "none", payload=None) == frozenset({"pr", "snoozed"})


# ── The `$` cost column ─────────────────────────────────────────────────────


@pytest.fixture
def costed(cache_dir, tmp_path, monkeypatch):
    """Give a worktree path a `wt-cost` cell, as the daemon's fast tick would."""

    def _seed(usd, path=tmp_path / "wt"):
        cache_mod.atomic_write(
            cache_mod.cwd_cache("wt-cost", path), "" if usd is None else str(usd)
        )
        return _wt(path=str(path))

    return _seed


@pytest.mark.covers("table.columns~1")
def test_cost_column_is_absent_by_default(cache_dir):
    """No `$` unless the app opts in — a machine whose Claude Code reports
    nothing must not grow a permanently blank column."""
    assert "$" not in column_labels(show_tickets=False)
    assert "$" not in column_labels(show_tickets=True)
    assert len(_plain(_wt())) == len(column_labels(show_tickets=False))


@pytest.mark.covers("table.columns~1")
def test_cost_column_trails_every_other_column(cache_dir):
    cols = column_labels(show_tickets=True, show_cost=True)
    assert cols[-1] == "$"
    assert cols[-2] == "Title"


@pytest.mark.covers("table.columns~1")
def test_cost_cell_count_matches_columns(costed):
    wt = costed(5.0)
    for show_tickets in (False, True):
        cells = worktree_cells(
            wt, None, "none", payload=None, show_tickets=show_tickets, show_cost=True
        )
        cols = column_labels(show_tickets=show_tickets, show_cost=True)
        assert len(cells) == len(cols)


@pytest.mark.covers("table.tooltips~1")
def test_cost_column_has_a_header_tooltip(cache_dir):
    assert _HEADER_TOOLTIPS["$"]


@pytest.mark.parametrize(
    ("wait", "state", "glyph", "tip"),
    [
        ("", "unread 2000-01-01T00:00:00Z", "●", "New answer ("),
        ("", "read 2000-01-01T00:00:00Z", "○", "Last answer ("),
        ("question", "unread 2000-01-01T00:00:00Z", "❓", "Waiting on your answer"),
        ("", "", "", None),
    ],
)
@pytest.mark.covers("table.answer-glyph~1")
def test_wait_column_shows_the_latest_answer_when_nothing_waits(
    cache_dir, wait, state, glyph, tip
):
    wt = _wt()
    cache_mod.write_session_wait_cache(wt.path, wait)
    cache_mod.write_session_answer_cache(wt.path, "Merged #31." if state else "", state)
    assert _plain(wt)[_col(_WAIT_ICON)] == glyph
    got = row_tooltips(wt, "none", payload=None, show_tickets=False)[_col(_WAIT_ICON)]
    if tip is None:
        assert got is None
    elif wait:
        assert got == "Waiting on your answer to a question"
    else:
        assert got.startswith(tip)
        assert got.endswith("Merged #31.")


@pytest.mark.covers("table.held-glyph~1")
def test_wait_column_marks_a_worktree_held_by_another_session(cache_dir):
    wt = _wt()
    cache_mod.write_held_by_cache(wt.path, "/x/host")
    assert _plain(wt)[_col(_WAIT_ICON)] == "⇢"
    tip = row_tooltips(wt, "none", payload=None, show_tickets=False)[_col(_WAIT_ICON)]
    assert tip == "Worked on by the session in /x/host — f focuses it"
    cache_mod.write_held_by_cache(wt.path, "")
    assert _plain(wt)[_col(_WAIT_ICON)] == ""


@pytest.mark.covers("table.ports~1")
def test_ports_suffix_links_first_port_and_tooltip_lists_all(cache_dir):
    wt = _wt()
    cache_mod.write_ports_cache(wt.path, [3000, 3001])
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert cell.plain.endswith(" :3000 +1")
    links = {str(s.style) for s in cell.spans if "link" in str(s.style)}
    assert links == {"cyan link http://localhost:3000"}
    tip = row_tooltips(wt, "none", payload=None, show_tickets=False)[0]
    assert tip == "Listening on :3000, :3001 — http://localhost:3000"


@pytest.mark.covers("table.ports~1")
def test_blank_ports_cell_has_no_suffix_or_link(cache_dir):
    wt = _wt()
    cache_mod.write_ports_cache(wt.path, [])
    cell = worktree_cells(wt, None, "none", payload=None, show_tickets=False)[0]
    assert ":" not in cell.plain
    assert not [s for s in cell.spans if "link" in str(s.style)]
    assert row_tooltips(wt, "none", payload=None, show_tickets=False)[0] is None


@pytest.mark.covers("table.locked~1")
def test_locked_worktree_label_carries_lock_glyph():
    from cockpit.tui.widgets.worktree_table import _display_label

    wt = Worktree(path=Path("/tmp/wt"), branch="khivi/feat", branch_prefix="khivi/")
    assert _display_label(wt) == "feat"
    wt.locked = True
    assert _display_label(wt) == "🔒 feat"


@pytest.mark.covers("table.tooltips~1")
def test_ticket_state_tooltip_strips_control_characters():
    # The state name is tracker-authored and never passes `read_text`, so an ESC
    # in it could open its own OSC 8 link inside the hover text.
    payload = {
        "ticket": {
            "tickets": [{"id": "PE-1", "state": "\x1b]8;;http://evil\x1b\\Done"}]
        }
    }
    tips = row_tooltips(_wt(), "linear", payload=payload, show_tickets=True)
    tip = tips[_col(_STATUS_ICON, show_tickets=True)]
    assert "\x1b" not in tip
    assert tip.startswith("PE-1: ") and tip.endswith("Done")


@pytest.mark.covers("table.tooltips~1")
def test_no_tooltip_source_carries_an_esc_byte(cache_dir):
    """Every text source a hover can show (branch label, ticket id and state,
    ticket and PR URLs, author, PR title) holds a hostile ESC; no tip keeps it."""
    esc = "\x1b]8;;http://evil\x1b\\"
    wt = _wt(path=f"hostile{esc}", branch=f"khivi/x{esc}y" + "z" * 40)
    for stem, value in {
        "pr-author": f"kim{esc}",
        "pr-title": f"t{esc}" + "t" * 80,
        "pr-muted": "muted",
        "pr-state": "OPEN",
        "pr-checks": "✗",
    }.items():
        cache_mod.cwd_cache(stem, wt.path).write_text(value)
    payload = {
        "url": _PR_URL,  # shape-trusted GitHub URL: not sanitized by the table
        "ticket": {
            "tickets": [
                {"id": f"PE-1{esc}", "state": f"S{esc}", "url": f"https://t/{esc}"}
            ]
        },
    }
    tips = row_tooltips(wt, "linear", payload=payload, show_tickets=True)
    populated = [t for t in tips if t]
    assert len(populated) >= 6  # the hostile sources really reached tooltips
    assert [t for t in populated if "\x1b" in t] == []


@pytest.mark.covers("table.tooltips~1")
@pytest.mark.asyncio
async def test_hover_tooltip_is_literal_for_every_source(cache_dir, monkeypatch):
    """Markup-looking text from a real tooltip source (ticket id, state, URL)
    reaches the widget tooltip verbatim, not parsed as markup."""
    from textual.content import Content
    from textual.coordinate import Coordinate

    wt = _wt(path="hovermarkup2", branch="khivi/hover")
    payload = {
        "url": "https://x.example/[b]pr[/b]",
        "ticket": {
            "tickets": [
                {"id": "[red]PE-1[/]", "state": "[b]S[/b]", "url": "https://t/[/a]"}
            ]
        },
    }
    monkeypatch.setattr(
        "cockpit.tui.widgets.worktree_table.load_pr_payloads_by_branch",
        lambda repo: {wt.branch: payload},
    )

    class _TicketHost(App[None]):
        def compose(self) -> ComposeResult:
            yield WorktreeTable(show_tickets=True)

    app = _TicketHost()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory([("R", "R", None, "linear", [wt])])
        await pilot.pause()
        seen = []
        for label in ("PR", "Ticket", _STATUS_ICON):
            col = _col(label, show_tickets=True)
            tip = table._tooltip_for(Coordinate(1, col))
            assert tip and "[" in tip
            table.watch_hover_coordinate(Coordinate(0, 0), Coordinate(1, col))
            assert isinstance(table.tooltip, Content)
            assert table.tooltip.plain == tip
            seen.append(tip)
        assert any("[b]pr[/b]" in t for t in seen)
        assert any("[red]PE-1[/]" in t for t in seen)


@pytest.mark.covers("table.cursor-start~1")
@pytest.mark.asyncio
async def test_a_refresh_keeps_the_cursor_on_a_chosen_header(cache_dir):
    # The step-off-header hop is for the first render only. On later ticks a
    # cursor on a header is the user's pick, and `a` there asks the whole repo.
    a, b = _wt(path="hdr-a", branch="khivi/a"), _wt(path="hdr-b", branch="khivi/b")
    inventory: Inventory = [
        ("A", "A", None, "none", [a]),
        ("B", "B", None, "none", [b]),
    ]
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        table.update_inventory(inventory)
        await pilot.pause()
        assert table.current_path() == str(a.path)
        table.move_cursor(row=2)  # B's header, not row 0
        table.update_inventory(inventory)
        await pilot.pause()
        assert table.cursor_row == 2
        assert table.current_path() is None


@pytest.mark.covers("table.cursor-start~1")
@pytest.mark.asyncio
async def test_rows_shifting_onto_a_header_still_step_off(cache_dir):
    # The cursor sat on a worktree row. A new repo above pushes a header under
    # its index; that header was never chosen, so the cursor steps off it.
    a, b = _wt(path="sh-a", branch="khivi/a"), _wt(path="sh-b", branch="khivi/b")
    app = _Host()
    async with app.run_test() as pilot:
        table = app.query_one(WorktreeTable)
        first: Inventory = [("A", "A", None, "none", [a])]
        table.update_inventory(first)
        await pilot.pause()
        assert table.cursor_row == 1 and table.current_path() == str(a.path)
        # Row 1 is now B's header: [hdr(Z), hdr(B), b, hdr(A), a].
        shifted: Inventory = [
            ("Z", "Z", None, "none", []),
            ("B", "B", None, "none", [b]),
            ("A", "A", None, "none", [a]),
        ]
        table.update_inventory(shifted)
        await pilot.pause()
        assert table.current_path() == str(b.path)
