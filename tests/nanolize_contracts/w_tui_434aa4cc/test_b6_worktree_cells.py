"""Worktree table cells read through public names and real flat-cache cells."""

from __future__ import annotations

import pytest
from rich.cells import cell_len

import cockpit.lib.cache as cache_mod
from cockpit.lib.cache import find_pr_payload
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import (
    ICON_PR_MUTED,
    ICON_PR_NUDGE,
    ROW_INDENT,
    column_labels,
    worktree_cells,
)

SLOT = 3  # glyph slot width observed on the original
LABEL_MAX = 22


def mkwt(tmp_path, name, branch, **kw):
    return Worktree(path=tmp_path / name, branch=branch, **kw)


def cells_of(wt, repo="r"):
    return worktree_cells(
        wt, None, "none", payload=find_pr_payload(wt.branch, repo), show_tickets=False
    )


def ws_text(label, glyph=""):
    return f"{ROW_INDENT}{glyph}{' ' * (SLOT - cell_len(glyph))}{label}"


def cell_at(wt, idx):
    return cells_of(wt)[idx]


def test_column_layout():
    labels = column_labels(show_tickets=False)
    assert len(labels) == 10
    assert labels[0] == "Workspace" and labels[2] == "PR"
    assert labels[6] == "CI" and labels[7] == "💬"
    assert labels[-2:] == ("Author", "Title")
    with_t = column_labels(show_tickets=True)
    assert len(with_t) == 12
    assert with_t[8] == "Ticket"


def test_cells_count_matches_columns(tmp_path):
    wt = mkwt(tmp_path, "a", "khivi/a")
    assert len(cells_of(wt)) == 10


@pytest.mark.parametrize(
    "unaddressed,total,expected",
    [
        (None, None, ""),
        ("0", "5", "0/5"),
        ("0", "0", ""),
        ("2", None, "2"),
        ("2", "0", "2"),
        ("2", "2", "2"),
        ("2", "5", "2/5"),
        ("3", "2", "3"),
        ("bad", "5", ""),
    ],
)
def test_comments_column_ratio(tmp_path, unaddressed, total, expected):
    wt = mkwt(tmp_path, "c", "khivi/c")
    if unaddressed is not None:
        cache_mod.cwd_cache("pr-comments", wt.path).write_text(unaddressed)
    if total is not None:
        cache_mod.cwd_cache("pr-comments-total", wt.path).write_text(total)
    cell = cell_at(wt, 7)
    assert cell.plain == expected
    if expected:
        assert ("green" if expected.startswith("0/") else "red") in str(cell.style)


def test_no_pr_leaves_pr_columns_blank(tmp_path):
    wt = mkwt(tmp_path, "bare", "khivi/bare")
    cells = cells_of(wt)
    assert cells[2].plain == ""
    assert cells[5].plain == ""
    assert cells[-2].plain == ""


def test_dirty_counts(tmp_path):
    wt = mkwt(tmp_path, "dirty", "khivi/dirty")
    cache_mod.cwd_cache("git-status", wt.path).write_text("1 2 3")
    cell = cell_at(wt, 3)
    assert cell.plain == "●1 ✎2 ✚3"
    assert "green" in str(cell.spans[0].style)
    assert "yellow" in str(cell.spans[1].style)


def test_dirty_zero_segments_omitted_and_clean_blank(tmp_path):
    a = mkwt(tmp_path, "p", "khivi/p")
    cache_mod.cwd_cache("git-status", a.path).write_text("0 0 4")
    assert cell_at(a, 3).plain == "✚4"
    b = mkwt(tmp_path, "q", "khivi/q")
    cache_mod.cwd_cache("git-status", b.path).write_text("0 0 0")
    assert cell_at(b, 3).plain == ""
    c = mkwt(tmp_path, "cold", "khivi/cold")
    assert cell_at(c, 3).plain == ""


def test_glyphs_prefix_workspace(tmp_path):
    muted = mkwt(tmp_path, "m", "khivi/silence", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-muted", muted.path).write_text("muted")
    assert cell_at(muted, 0).plain == ws_text("silence", ICON_PR_MUTED)

    loud = mkwt(tmp_path, "l", "khivi/loud", branch_prefix="khivi/")
    assert cell_at(loud, 0).plain == ws_text("loud")

    nudge = mkwt(tmp_path, "n", "khivi/ringing", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-nudge", nudge.path).write_text("ci")
    assert cell_at(nudge, 0).plain == ws_text("ringing", ICON_PR_NUDGE)

    both = mkwt(tmp_path, "b", "khivi/quiet", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-muted", both.path).write_text("muted")
    cache_mod.cwd_cache("pr-nudge", both.path).write_text("comments")
    assert cell_at(both, 0).plain == ws_text("quiet", ICON_PR_MUTED)

    empty = mkwt(tmp_path, "e", "khivi/calm", branch_prefix="khivi/")
    cache_mod.cwd_cache("pr-nudge", empty.path).write_text("")
    assert cell_at(empty, 0).plain == ws_text("calm")


def test_label_bare_across_repos(tmp_path):
    wt = mkwt(tmp_path, "mm", "master")
    assert cells_of(wt, "Cockpit")[0].plain == ws_text("master")
    assert cells_of(wt, "dotfiles")[0].plain == ws_text("master")


def test_long_label_ellipsized_and_soft_cap(tmp_path):
    long = mkwt(tmp_path, "x", "khivi/" + "x" * 40, branch_prefix="khivi/")
    assert len(long.label) > LABEL_MAX + 1
    assert cell_at(long, 0).plain == ws_text(long.label[:LABEL_MAX] + "…")
    exact = "x" * (LABEL_MAX + 1)
    wt = mkwt(tmp_path, "y", f"khivi/{exact}", branch_prefix="khivi/")
    assert wt.label == exact
    assert cell_at(wt, 0).plain == ws_text(exact)
