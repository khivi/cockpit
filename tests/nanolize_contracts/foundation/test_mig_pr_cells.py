"""Per-worktree PR flat cells (migrated from tests/lib/test_cache.py)."""

from __future__ import annotations

from typing import Any

import pytest

import cockpit.lib.cache as cache_mod

STEMS = (
    "pr-state",
    "pr-num",
    "pr-title",
    "pr-muted",
    "pr-comments",
    "pr-comments-total",
    "pr-author",
    "pr-nudge",
    "pr-ticket",
    "pr-base",
    "pr-snoozed",
    "pr-checks",
)


@pytest.fixture
def wt(tmp_path):
    path = tmp_path / "wt"
    path.mkdir()
    yield path
    for stem in STEMS:
        cache_mod.cwd_cache(stem, path).unlink(missing_ok=True)


def write(path, **kw):
    base: dict[str, Any] = {
        "state": "OPEN",
        "is_draft": False,
        "review_decision": "",
        "number": 5,
        "title": "T",
    }
    base.update(kw)
    cache_mod.write_worktree_pr_cache(path, **base)


def cell(path, stem):
    return cache_mod.cwd_cache(stem, path).read_text()


def test_resolves_state_and_basic_cells(wt):
    write(wt, review_decision="APPROVED", number=17, title="Hello", ci_glyph="✓")
    assert cell(wt, "pr-state") == "APPROVED"
    assert cell(wt, "pr-num") == "17"
    assert cell(wt, "pr-title") == "Hello"
    assert cell(wt, "pr-checks") == "✓"


def test_draft_overrides_open(wt):
    write(wt, is_draft=True)
    assert cell(wt, "pr-state") == "DRAFT"


def test_closed_state_preserved(wt):
    write(wt, state="MERGED", review_decision="APPROVED", number=19)
    assert cell(wt, "pr-state") == "MERGED"


def test_comments_and_total(wt):
    write(wt, comments=3, total=5)
    assert cell(wt, "pr-comments") == "3"
    assert cell(wt, "pr-comments-total") == "5"


def test_zero_comments_and_total_write_empty(wt):
    write(wt, comments=0, total=0)
    assert cell(wt, "pr-comments") == ""
    assert cell(wt, "pr-comments-total") == ""


def test_author_nudge_ticket(wt):
    write(wt, author="alice", nudge="conflicts", ticket_id="ENG-1")
    assert cell(wt, "pr-author") == "alice"
    assert cell(wt, "pr-nudge") == "conflicts"
    assert cell(wt, "pr-ticket") == "ENG-1"


def test_defaults_are_empty(wt):
    write(wt)
    assert cell(wt, "pr-author") == ""
    assert cell(wt, "pr-nudge") == ""
    assert cell(wt, "pr-ticket") == ""
    assert cell(wt, "pr-muted") == ""


def test_muted_then_unmuted_clears_cell(wt):
    write(wt, muted="muted")
    assert cell(wt, "pr-muted") == "muted"
    write(wt, muted="")
    assert cell(wt, "pr-muted") == ""


def test_base_and_snoozed(wt):
    write(wt, base="khivi/root", snoozed="snoozed")
    assert cell(wt, "pr-base") == "khivi/root"
    assert cell(wt, "pr-snoozed") == "snoozed"


def test_clear_pr_flat_cells_empties_all(wt):
    write(
        wt,
        number=9,
        title="x",
        comments=2,
        total=4,
        author="a",
        nudge="n",
        ticket_id="K-1",
        base="b",
        snoozed="snoozed",
        muted="muted",
        ci_glyph="✓",
    )
    cache_mod.clear_pr_flat_cells(wt)
    for stem in STEMS:
        assert cell(wt, stem) == ""


def test_cells_keyed_per_worktree(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    try:
        write(a, number=1)
        write(b, number=2)
        assert cell(a, "pr-num") == "1"
        assert cell(b, "pr-num") == "2"
    finally:
        for p in (a, b):
            for stem in STEMS:
                cache_mod.cwd_cache(stem, p).unlink(missing_ok=True)
