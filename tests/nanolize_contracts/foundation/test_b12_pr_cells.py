"""Migrated PR flat-cell writer tests, reached through cwd_cache."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

ROOT_TMP = tempfile.mkdtemp(prefix="b12cells-")
os.environ["COCKPIT_HOME"] = str(Path(ROOT_TMP) / "home")
os.environ["HOME"] = str(Path(ROOT_TMP) / "userhome")

import pytest  # noqa: E402

import cockpit.lib.cache as cache_mod  # noqa: E402


@pytest.fixture
def wt(tmp_path):
    d = tmp_path / "wt"
    d.mkdir()
    return d


def cell(stem, wt):
    return cache_mod.cwd_cache(stem, wt).read_text()


def write(wt, **kw):
    args = dict(state="OPEN", is_draft=False, review_decision="", number=1, title="t")
    args.update(kw)
    cache_mod.write_worktree_pr_cache(wt, **args)


def test_resolves_state_and_fields(wt):
    write(wt, review_decision="APPROVED", number=17, title="Hello", ci_glyph="✓")
    assert cell("pr-state", wt) == "APPROVED"
    assert cell("pr-num", wt) == "17"
    assert cell("pr-title", wt) == "Hello"
    assert cell("pr-checks", wt) == "✓"


def test_draft_overrides_open(wt):
    write(wt, is_draft=True)
    assert cell("pr-state", wt) == "DRAFT"


def test_closed_state_preserved(wt):
    write(wt, state="MERGED", review_decision="APPROVED")
    assert cell("pr-state", wt) == "MERGED"


def test_comments_and_total(wt):
    write(wt, review_decision="CHANGES_REQUESTED", comments=2, total=5)
    assert cell("pr-comments", wt) == "2"
    assert cell("pr-comments-total", wt) == "5"


def test_zero_comments_and_total_write_empty(wt):
    write(wt, comments=0, total=0)
    assert cell("pr-comments", wt) == ""
    assert cell("pr-comments-total", wt) == ""


def test_author_nudge_ticket_written(wt):
    write(wt, author="octocat", nudge="ci", ticket_id="VfqsfqUd")
    assert cell("pr-author", wt) == "octocat"
    assert cell("pr-nudge", wt) == "ci"
    assert cell("pr-ticket", wt) == "VfqsfqUd"


def test_defaults_write_empty_cells(wt):
    write(wt)
    assert cell("pr-author", wt) == ""
    assert cell("pr-nudge", wt) == ""
    assert cell("pr-ticket", wt) == ""


def test_muted_set_then_cleared(wt):
    write(wt, muted="muted")
    assert cell("pr-muted", wt) == "muted"
    write(wt, muted="")
    assert cell("pr-muted", wt) == ""


@pytest.mark.parametrize("count,expected", [(5, "5"), (-1, ""), (0, "0")])
def test_base_relative_payload(wt, count, expected):
    cache_mod.write_base_distance(wt, count)
    cache_mod.write_base_ahead(wt, count)
    assert cell("base-distance", wt) == expected
    assert cell("base-ahead", wt) == expected


PR_STEMS = (
    "pr-state", "pr-num", "pr-title", "pr-muted", "pr-comments", "pr-comments-total",
    "pr-author", "pr-nudge", "pr-ticket", "pr-base", "pr-snoozed", "pr-checks",
)


def test_clear_pr_flat_cells_empties_written_cells(wt):
    write(
        wt, review_decision="APPROVED", number=17, title="Hello", ci_glyph="✓",
        comments=3, total=5, author="octocat", nudge="ci", ticket_id="T1",
        muted="muted", base="main", snoozed="1",
    )
    assert cell("pr-num", wt) == "17"
    assert cell("pr-author", wt) == "octocat"
    cache_mod.clear_pr_flat_cells(wt)
    for stem in PR_STEMS:
        assert cell(stem, wt) == "", stem
