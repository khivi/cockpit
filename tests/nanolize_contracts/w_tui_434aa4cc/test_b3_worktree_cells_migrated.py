"""Migrated worktree-table cell checks, through public names only."""

from __future__ import annotations

from rich.cells import cell_len

from cockpit.lib.cache import find_pr_payload
from cockpit.lib.git import Worktree
from cockpit.tui.widgets.worktree_table import ROW_INDENT, column_labels, worktree_cells

SLOT = 3


def mkwt(tmp_path, name, branch, **kw):
    return Worktree(path=tmp_path / name, branch=branch, **kw)


def ws(label):
    return f"{ROW_INDENT}{' ' * SLOT}{label}"


def test_cell_count_matches_columns(tmp_path):
    wt = mkwt(tmp_path, "feat", "khivi/feat-x")
    cols = column_labels(show_tickets=False)
    cells = worktree_cells(
        wt, None, "none", payload=find_pr_payload(wt.branch, "repo"), show_tickets=False
    )
    assert len(cells) == len(cols) == 10
    assert cols == (
        "Workspace",
        "✋",
        "PR",
        "✎",
        "📝",
        "🔀",
        "CI",
        "💬",
        "Author",
        "Title",
    )
    lin = column_labels(show_tickets=True)
    cells_t = worktree_cells(
        wt, None, "none", payload=find_pr_payload(wt.branch, "repo"), show_tickets=True
    )
    assert len(cells_t) == len(lin) == 12
    assert lin == (
        "Workspace",
        "✋",
        "PR",
        "✎",
        "📝",
        "🔀",
        "CI",
        "💬",
        "Ticket",
        "📍",
        "Author",
        "Title",
    )


def test_workspace_label_strips_prefix(tmp_path):
    wt = mkwt(tmp_path, "feat", "khivi/my-feature", branch_prefix="khivi/")
    cells = worktree_cells(
        wt, None, "none", payload=find_pr_payload(wt.branch, "repo"), show_tickets=False
    )
    assert cells[0].plain == ws("my-feature")
    assert cell_len(cells[0].plain) == cell_len(ROW_INDENT) + SLOT + len("my-feature")


def test_workspace_tinted_by_repo_color(tmp_path):
    wt = mkwt(tmp_path, "c", "khivi/c", branch_prefix="khivi/")
    colored = worktree_cells(
        wt, "Blue", "none", payload=find_pr_payload(wt.branch, "r"), show_tickets=False
    )[0]
    plain = worktree_cells(
        wt, None, "none", payload=find_pr_payload(wt.branch, "r"), show_tickets=False
    )[0]
    assert colored.plain == ws("c") == plain.plain
    assert colored.spans
    assert [str(sp.style) for sp in plain.spans] == ["bold"]
