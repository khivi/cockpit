"""Per-worktree PR flat cells written by lib.cache.write_worktree_pr_cache."""

from __future__ import annotations

from typing import Any

import pytest

import cockpit.lib.cache as cache_mod

STEMS = ("pr-base", "pr-snoozed", "pr-state", "pr-num", "pr-title")


@pytest.fixture
def wt(tmp_path):
    path = tmp_path / "wt"
    path.mkdir()
    yield path
    for stem in STEMS:
        cache_mod.cwd_cache(stem, path).unlink(missing_ok=True)


def write_cells(path, **kw):
    base: dict[str, Any] = {
        "state": "OPEN",
        "is_draft": False,
        "review_decision": "",
        "number": 5,
        "title": "",
    }
    base.update(kw)
    cache_mod.write_worktree_pr_cache(path, **base)


def test_write_worktree_pr_cache_writes_base(wt):
    write_cells(wt, base="khivi/root")
    assert cache_mod.cwd_cache("pr-base", wt).read_text() == "khivi/root"


def test_write_worktree_pr_cache_default_base_empty(wt):
    write_cells(wt)
    assert cache_mod.cwd_cache("pr-base", wt).read_text() == ""
    write_cells(wt, base="khivi/root")
    write_cells(wt)
    assert cache_mod.cwd_cache("pr-base", wt).read_text() == ""


def test_write_worktree_pr_cache_writes_and_clears_snoozed_cell(wt):
    write_cells(wt, number=1, title="t", snoozed="snoozed")
    assert cache_mod.cwd_cache("pr-snoozed", wt).read_text() == "snoozed"
    write_cells(wt, number=1, title="t")
    assert cache_mod.cwd_cache("pr-snoozed", wt).read_text() == ""
