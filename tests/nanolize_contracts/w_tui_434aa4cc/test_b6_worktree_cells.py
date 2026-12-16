"""Migrated worktree_cells tests that need no patched internals."""

from __future__ import annotations

import pytest
from rich.cells import cell_len

import cockpit.lib.cache as cache_mod
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import (
    ICON_PR_MUTED,
    ICON_PR_NUDGE,
    ROW_INDENT,
    column_labels,
    worktree_cells,
)

STATUS_SLOT = 3
LABEL_MAX = 22
RULE_WIDTH = 29


@pytest.fixture
def seed(tmp_path):
    written = []

    def put(wt, stem, text):
        p = cache_mod.cwd_cache(stem, wt.path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        written.append(p)

    yield put
    for p in written:
        p.unlink(missing_ok=True)


@pytest.fixture
def wt_factory(tmp_path):
    def mkwt(path="feat", branch="khivi/feat-x", **kw):
        return Worktree(path=tmp_path / path, branch=branch, **kw)

    return mkwt


def cells_of(wt, depth=0):
    return worktree_cells(wt, "r", None, "none", show_tickets=False, depth=depth)


def col(label):
    return column_labels(show_tickets=False).index(label)


def ws(label, *, depth=0, glyph=""):
    slot = glyph + " " * (STATUS_SLOT - cell_len(glyph))
    return f"{ROW_INDENT}{'  └ ' if depth else ''}{slot}{label}"


def test_all_addressed_shows_green_ratio(wt_factory, seed):
    wt = wt_factory(branch="khivi/addressed")
    seed(wt, "pr-comments", "0")
    seed(wt, "pr-comments-total", "7")
    cell = cells_of(wt)[col("💬")]
    assert cell.plain == "0/7"
    assert "green" in str(cell.style)


def test_no_pr_leaves_columns_blank(wt_factory):
    cells = [c.plain for c in cells_of(wt_factory(branch="khivi/bare"))]
    approval = column_labels(show_tickets=False)[5]
    assert approval == "🔀"
    assert cells[col("PR")] == ""
    assert cells[col("Author")] == ""
    assert cells[col(approval)] == ""


def test_muted_pr_prefixes_workspace_glyph(wt_factory, seed):
    wt = wt_factory(branch="khivi/silence", branch_prefix="khivi/")
    seed(wt, "pr-muted", "muted")
    assert cells_of(wt)[0].plain == ws("silence", glyph=ICON_PR_MUTED)


def test_unmuted_pr_has_no_glyph(wt_factory):
    wt = wt_factory(branch="khivi/loud", branch_prefix="khivi/")
    assert cells_of(wt)[0].plain == ws("loud")


def test_nudge_pr_prefixes_bell_glyph(wt_factory, seed):
    wt = wt_factory(branch="khivi/ringing", branch_prefix="khivi/")
    seed(wt, "pr-nudge", "ci")
    assert cells_of(wt)[0].plain == ws("ringing", glyph=ICON_PR_NUDGE)


def test_mute_wins_over_nudge_glyph(wt_factory, seed):
    wt = wt_factory(branch="khivi/quiet", branch_prefix="khivi/")
    seed(wt, "pr-muted", "muted")
    seed(wt, "pr-nudge", "comments")
    assert cells_of(wt)[0].plain == ws("quiet", glyph=ICON_PR_MUTED)


def test_empty_nudge_cell_has_no_glyph(wt_factory, seed):
    wt = wt_factory(branch="khivi/calm", branch_prefix="khivi/")
    seed(wt, "pr-nudge", "")
    assert cells_of(wt)[0].plain == ws("calm")


def test_dirty_column_renders_counts(wt_factory, seed):
    wt = wt_factory(path="dirtywt", branch="khivi/dirty")
    seed(wt, "git-status", "1 2 3")
    dirty = cells_of(wt)[3]
    assert dirty.plain == "●1 ✎2 ✚3"
    assert "green" in str(dirty.spans[0].style)
    assert "yellow" in str(dirty.spans[1].style)


def test_dirty_column_omits_zero_segments(wt_factory, seed):
    wt = wt_factory(path="partialdirty", branch="khivi/partial")
    seed(wt, "git-status", "0 0 4")
    assert cells_of(wt)[3].plain == "✚4"


def test_dirty_column_blank_when_clean_or_missing(wt_factory, seed):
    wt = wt_factory(path="cleanwt", branch="khivi/clean")
    assert cells_of(wt)[3].plain == ""
    seed(wt, "git-status", "0 0 0")
    assert cells_of(wt)[3].plain == ""


def test_label_stays_bare_across_repos(wt_factory):
    wt = wt_factory(branch="master")
    for repo in ("Cockpit", "dotfiles"):
        cell = worktree_cells(wt, repo, None, "none", show_tickets=False)[0]
        assert cell.plain == ws("master")


def test_long_workspace_label_is_ellipsized(wt_factory):
    wt = wt_factory(branch="khivi/" + "x" * 40, branch_prefix="khivi/")
    assert len(wt.label) > LABEL_MAX + 1
    assert cells_of(wt)[0].plain == ws(wt.label[:LABEL_MAX] + "…")


def test_label_one_over_the_cap_passes_through_whole(wt_factory):
    exact = "x" * (LABEL_MAX + 1)
    wt = wt_factory(branch=f"khivi/{exact}", branch_prefix="khivi/")
    assert wt.label == exact
    assert cells_of(wt)[0].plain == ws(exact)


def test_widest_row_fits_rule_and_stacked_overhangs(wt_factory, seed):
    belled = wt_factory(branch="khivi/" + "w" * 40, branch_prefix="khivi/")
    seed(belled, "pr-nudge", "ci")
    quiet = wt_factory(path="q", branch="khivi/" + "q" * 40, branch_prefix="khivi/")
    assert cell_len(cells_of(belled)[0].plain) == cell_len(cells_of(quiet)[0].plain) == RULE_WIDTH
    assert cell_len(cells_of(belled, depth=1)[0].plain) == RULE_WIDTH + 4
