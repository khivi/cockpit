"""Tests for cockpit/lib/cache.py — cockpit-cache writers and refreshers."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

import cockpit.lib.cache as cache_mod
from cockpit.lib.gh import PR
from cockpit.lib.git import Worktree
from cockpit.lib.nudges import NudgePref


def _pr(**overrides) -> PR:
    base: dict = {
        "number": 1,
        "title": "t",
        "branch": "khivi/feature",
        "url": "https://example/pr/1",
        "author": "khivi",
        "is_draft": False,
        "review_decision": "REVIEW_REQUIRED",
        "mergeable": "MERGEABLE",
        "ci": "passed",
        "unaddressed": 0,
        "total_from_others": 0,
        "state": "OPEN",
        "updated_at": "",
    }
    base.update(overrides)
    return PR(**base)


_WT_PATH = Path("/tmp/wt")
# The flat cells are keyed by the worktree path, slugged; every assertion below
# reads the cell `_WT_PATH` owns.
_KEY = cache_mod._cwd_key(_WT_PATH)


def _wt(
    branch: str = "khivi/feature",
    *,
    rebasing: bool = False,
    merging: bool = False,
    dirty: int = 0,
) -> Worktree:
    return Worktree(
        path=_WT_PATH,
        branch=branch,
        rebasing=rebasing,
        merging=merging,
        dirty_count=dirty,
    )


# ── write_worktree_pr_cache (daemon-tick path, lib.cache) ────────────────────


def test_write_worktree_pr_cache_resolves_state(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="APPROVED",
        number=17,
        title="Hello",
        ci_glyph="✓",
    )
    assert (cache_dir / f"pr-state-{_KEY}").read_text() == "APPROVED"
    assert (cache_dir / f"pr-num-{_KEY}").read_text() == "17"
    assert (cache_dir / f"pr-title-{_KEY}").read_text() == "Hello"
    assert (cache_dir / f"pr-checks-{_KEY}").read_text() == "✓"


def test_write_worktree_pr_cache_draft_overrides_open(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=True,
        review_decision="",
        number=18,
        title="Draft",
    )
    assert (cache_dir / f"pr-state-{_KEY}").read_text() == "DRAFT"


def test_write_worktree_pr_cache_closed_state_preserved(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="MERGED",
        is_draft=False,
        review_decision="APPROVED",
        number=19,
        title="Done",
    )
    assert (cache_dir / f"pr-state-{_KEY}").read_text() == "MERGED"


def test_write_worktree_pr_cache_writes_comments(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="CHANGES_REQUESTED",
        number=20,
        title="Review me",
        comments=3,
    )
    assert (cache_dir / f"pr-comments-{_KEY}").read_text() == "3"


def test_write_worktree_pr_cache_zero_comments_writes_empty(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=21,
        title="Clean",
        comments=0,
    )
    assert (cache_dir / f"pr-comments-{_KEY}").read_text() == ""


def test_write_worktree_pr_cache_writes_comments_total(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=24,
        title="Threads",
        comments=2,
        total=5,
    )
    assert (cache_dir / f"pr-comments-{_KEY}").read_text() == "2"
    assert (cache_dir / f"pr-comments-total-{_KEY}").read_text() == "5"


def test_write_worktree_pr_cache_zero_total_writes_empty(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=25,
        title="None",
        comments=0,
        total=0,
    )
    assert (cache_dir / f"pr-comments-total-{_KEY}").read_text() == ""


def test_write_worktree_pr_cache_writes_author(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=22,
        title="Theirs",
        author="octocat",
    )
    assert (cache_dir / f"pr-author-{_KEY}").read_text() == "octocat"


def test_write_worktree_pr_cache_default_author_empty(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=23,
        title="Mine",
    )
    assert (cache_dir / f"pr-author-{_KEY}").read_text() == ""


def test_write_worktree_pr_cache_writes_nudge(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=26,
        title="Failing",
        nudge="ci",
    )
    assert (cache_dir / f"pr-nudge-{_KEY}").read_text() == "ci"


def test_write_worktree_pr_cache_default_nudge_empty(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=27,
        title="Clean",
    )
    assert (cache_dir / f"pr-nudge-{_KEY}").read_text() == ""


def test_write_worktree_pr_cache_writes_ticket(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=28,
        title="Trello card",
        ticket_id="VfqsfqUd",
    )
    assert (cache_dir / f"pr-ticket-{_KEY}").read_text() == "VfqsfqUd"


def test_write_worktree_pr_cache_default_ticket_empty(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=29,
        title="No ticket",
    )
    assert (cache_dir / f"pr-ticket-{_KEY}").read_text() == ""


@pytest.mark.parametrize(
    "block,expected",
    [
        (None, ""),
        ({}, ""),
        ({"tickets": []}, ""),
        ({"tickets": [{"id": "PE-4608", "state": "Dev Done"}]}, "PE-4608"),
        ({"tickets": [{"id": "VfqsfqUd"}, {"id": "AbCdEf12"}]}, "VfqsfqUd"),
        ({"tickets": [{"state": "Done"}]}, ""),
        # Trello: the block carries its provider, so the pill shows the card
        # number (not the opaque short link); id fallback when it is unset.
        (
            {
                "provider": "trello",
                "tickets": [{"id": "VfqsfqUd", "title": "#122"}],
            },
            "#122",
        ),
        ({"provider": "trello", "tickets": [{"id": "VfqsfqUd"}]}, "VfqsfqUd"),
        # A card-name fallback is truncated so it can't widen the statusline pill.
        (
            {"provider": "trello", "tickets": [{"id": "x", "title": "y" * 60}]},
            "y" * 39 + "…",
        ),
    ],
)
def test_ticket_pill_id(block, expected):
    assert cache_mod.ticket_pill_id(block) == expected


@pytest.mark.parametrize(
    "t,provider,kwargs,expected",
    [
        ({"id": "PE-1"}, "linear", {}, "PE-1"),
        ({"id": "V1", "title": "#122"}, "trello", {}, "#122"),
        ({"id": "V1"}, "trello", {}, "V1"),
        ({}, "trello", {"missing": "?"}, "?"),
        ({"id": "V1", "title": "abcdef"}, "trello", {"max_len": 4}, "abc…"),
        # Truncation is Trello-only; a non-Trello id is returned as-is.
        ({"id": "PROJ-1234567"}, "jira", {"max_len": 4}, "PROJ-1234567"),
    ],
)
def test_ticket_display(t, provider, kwargs, expected):
    assert cache_mod.ticket_display(t, provider, **kwargs) == expected


# ── refresh_pr_data / refresh_pr_checks read the per-PR JSON snapshot ──────


def test_refresh_pr_data_writes_no_pr_sentinel(cache_dir):
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=None):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/foo")
    assert (cache_dir / f"pr-state-{_KEY}").read_text() == ""
    assert (cache_dir / f"pr-num-{_KEY}").read_text() == ""
    assert (cache_dir / f"pr-title-{_KEY}").read_text() == ""
    assert (cache_dir / f"pr-comments-{_KEY}").read_text() == ""
    assert (cache_dir / f"pr-comments-total-{_KEY}").read_text() == ""
    assert (cache_dir / f"pr-nudge-{_KEY}").read_text() == ""
    assert (cache_dir / f"pr-ticket-{_KEY}").read_text() == ""


def test_refresh_pr_data_populates_ticket_from_json_snapshot(cache_dir):
    payload = {
        "state": "OPEN",
        "isDraft": False,
        "review": "",
        "number": 91,
        "title": "Linear work",
        "ticket": {"tickets": [{"id": "PE-4608", "state": "Doing"}]},
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/fnox")
    assert (cache_dir / f"pr-ticket-{_KEY}").read_text() == "PE-4608"


def test_refresh_pr_data_trello_ticket_cell_is_number_not_short_link(cache_dir):
    # The statusline pill must show the human card number, not the opaque short
    # link — the block's `provider` drives `ticket_pill_id`'s Trello branch.
    payload = {
        "state": "OPEN",
        "isDraft": False,
        "review": "",
        "number": 91,
        "title": "Trello work",
        "ticket": {
            "provider": "trello",
            "tickets": [{"id": "VfqsfqUd", "state": "Doing", "title": "#122"}],
        },
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/fnox")
    assert (cache_dir / f"pr-ticket-{_KEY}").read_text() == "#122"


def test_refresh_pr_data_populates_nudge_from_json_snapshot(cache_dir):
    payload = {
        "state": "OPEN",
        "isDraft": False,
        "review": "",
        "number": 88,
        "title": "Failing",
        "nudge": "ci",
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/ci")
    assert (cache_dir / f"pr-nudge-{_KEY}").read_text() == "ci"


def test_refresh_pr_data_populates_from_json_snapshot(cache_dir):
    payload = {
        "state": "OPEN",
        "isDraft": False,
        "review": "CHANGES_REQUESTED",
        "number": 99,
        "title": "Fix it",
        "unaddressed": 2,
        "total": 5,
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/bar")
    assert (cache_dir / f"pr-state-{_KEY}").read_text() == "CHANGES_REQUESTED"
    assert (cache_dir / f"pr-num-{_KEY}").read_text() == "99"
    assert (cache_dir / f"pr-title-{_KEY}").read_text() == "Fix it"
    assert (cache_dir / f"pr-comments-{_KEY}").read_text() == "2"
    assert (cache_dir / f"pr-comments-total-{_KEY}").read_text() == "5"


def test_refresh_pr_data_zero_unaddressed_writes_empty(cache_dir):
    payload = {
        "state": "OPEN",
        "isDraft": False,
        "review": "",
        "number": 5,
        "title": "t",
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/clean")
    assert (cache_dir / f"pr-comments-{_KEY}").read_text() == ""


def test_refresh_pr_data_resolves_draft(cache_dir):
    payload = {
        "state": "OPEN",
        "isDraft": True,
        "review": "",
        "number": 12,
        "title": "wip",
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/draft")
    assert (cache_dir / f"pr-state-{_KEY}").read_text() == "DRAFT"


def test_refresh_pr_checks_writes_no_pr_sentinel(cache_dir):
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=None):
        cache_mod.refresh_pr_checks(_WT_PATH, "khivi/foo")
    assert (cache_dir / f"pr-checks-{_KEY}").read_text() == ""


@pytest.mark.parametrize(
    "ci,expected",
    [
        ("passed", "✓"),
        ("pending", "•"),
        ("failed:lint", "✗"),
        ("none", ""),
        ("", ""),
    ],
    ids=["passed", "pending", "failed", "no-runs", "unknown"],
)
def test_refresh_pr_checks_derives_glyph_from_json(cache_dir, ci, expected):
    """Daemon-written JSON snapshot is the single source for both the cmux
    sidebar pill and the footer's pr-checks cell — same ci → same glyph."""
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value={"ci": ci}):
        cache_mod.refresh_pr_checks(_WT_PATH, "khivi/feat")
    assert (cache_dir / f"pr-checks-{_KEY}").read_text() == expected


# ── write_base_distance / write_base_ahead (lib.cache) ─────────────────────


@pytest.mark.parametrize(
    "writer,cache_file",
    [
        (cache_mod.write_base_distance, f"base-distance-{_KEY}"),
        (cache_mod.write_base_ahead, f"base-ahead-{_KEY}"),
    ],
    ids=["write_base_distance", "write_base_ahead"],
)
@pytest.mark.parametrize(
    "branch,count,expected",
    [
        ("khivi/feature", 5, "5"),
        ("khivi/feature", -1, ""),
        ("khivi/feature", 0, "0"),
    ],
    ids=[
        "writes_payload",
        "empty_on_negative_count",
        "zero_count_is_valid",
    ],
)
def test_write_base_relative_payload(
    cache_dir, writer, cache_file, branch, count, expected
):
    """0 commits is a legitimate, fresh observation; the reader hides 0
    but the writer preserves it for staleness gating."""
    writer(_WT_PATH, count)
    assert (cache_dir / cache_file).read_text() == expected


# ── atomic_write (lib.cache) ────────────────────────────────────────────────


def test_atomic_write_uses_a_fresh_tmp_per_write(cache_dir, monkeypatch):
    """Two concurrent writers (daemon + a renderer-spawned `warm`) must never
    share a tmp path, so each write gets its own exclusively created tmp."""
    seen_tmp: list[Path] = []
    real_replace = os.replace

    def _spy_replace(src, dst):
        seen_tmp.append(Path(src))
        real_replace(src, dst)

    monkeypatch.setattr(cache_mod.os, "replace", _spy_replace)
    target = cache_dir / f"pr-state-{_KEY}"
    cache_mod.atomic_write(target, "hello")
    cache_mod.atomic_write(target, "again")

    assert len(seen_tmp) == 2 and seen_tmp[0] != seen_tmp[1]
    assert all(t.name.startswith(f"pr-state-{_KEY}.tmp.") for t in seen_tmp)
    assert target.read_text() == "again"
    # No stray tmp file left behind after the rename.
    assert list(cache_dir.iterdir()) == [target]


@pytest.mark.covers("cache.flat-dir-private~1")
def test_atomic_write_never_follows_a_planted_tmp_link(cache_dir, tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    target = cache_dir / "model-s"
    for pid in range(os.getpid() - 2, os.getpid() + 3):
        (cache_dir / f"model-s.tmp.{pid}").symlink_to(victim)
    cache_mod.atomic_write(target, "cell")
    assert victim.read_text() == "keep"
    assert target.read_text() == "cell"
    assert oct(target.stat().st_mode & 0o777) == oct(0o600)


@pytest.mark.covers("cache.flat-dir-private~1")
def test_flat_cache_dir_is_created_private_and_tightened(tmp_path, monkeypatch):
    flat = tmp_path / "flat"
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", flat)
    assert cache_mod._ensure_flat_cache_dir() == flat
    assert flat.stat().st_mode & 0o077 == 0
    flat.chmod(0o755)
    # The check runs once per process per path; clear it to re-run the guard.
    cache_mod._validated_flat_dir.cache_clear()
    cache_mod._ensure_flat_cache_dir()
    assert flat.stat().st_mode & 0o077 == 0


def test_flat_cache_dir_is_recreated_after_removal(tmp_path, monkeypatch):
    flat = tmp_path / "flat"
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", flat)
    cache_mod._ensure_flat_cache_dir()
    flat.rmdir()
    assert cache_mod._ensure_flat_cache_dir() == flat
    assert flat.is_dir()


def test_flat_cache_dir_refuses_a_symlink_swapped_in_later(tmp_path, monkeypatch):
    flat = tmp_path / "flat"
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", flat)
    cache_mod._ensure_flat_cache_dir()
    flat.rmdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    flat.symlink_to(elsewhere)
    with pytest.raises(PermissionError):
        cache_mod._ensure_flat_cache_dir()


@pytest.mark.covers("cache.flat-dir-private~1")
def test_flat_cache_dir_refuses_a_symlink(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    flat = tmp_path / "flat"
    flat.symlink_to(elsewhere)
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", flat)
    with pytest.raises(PermissionError):
        cache_mod._ensure_flat_cache_dir()


def test_flat_cache_dir_name_is_per_user():
    assert cache_mod.FLAT_CACHE_DIR.name == f"cockpit-cache-{os.getuid()}"


def test_atomic_write_sequential_writers_leave_no_stray_tmp(cache_dir):
    """Two sequential writes (simulating daemon then `warm`) each clean up
    their own pid-suffixed tmp file and the final content wins."""
    target = cache_dir / f"pr-state-{_KEY}"
    cache_mod.atomic_write(target, "first")
    cache_mod.atomic_write(target, "second")
    assert target.read_text() == "second"
    assert list(cache_dir.iterdir()) == [target]


def test_cwd_key_slug_shape():
    """Slug must be filesystem-safe and unambiguous across cwds."""
    from pathlib import Path as _P

    a = cache_mod._cwd_key("/tmp/foo/repo")
    b = cache_mod._cwd_key("/tmp/foo/repo2")
    assert a != b
    assert "/" not in a
    assert not a.startswith("-")
    # Path / string inputs produce the same slug.
    assert cache_mod._cwd_key(_P("/tmp/foo/repo")) == a


@pytest.mark.covers("cache.flat-cells~2")
def test_flat_cells_keyed_by_worktree_not_branch(cache_dir, tmp_path):
    """Two worktrees in different repos sharing one branch label must not
    share a cell. Fails if a cell is ever keyed off the branch (or anything
    else that collapses to the branch), which merges unrelated repos' rows —
    the `khivi/ci-gatekeeper` regression AGENTS.md documents."""
    repo_a = tmp_path / "repoA" / "khivi-ci-gatekeeper"
    repo_b = tmp_path / "repoB" / "khivi-ci-gatekeeper"
    repo_a.mkdir(parents=True)
    repo_b.mkdir(parents=True)

    cache_mod.write_worktree_pr_cache(
        repo_a,
        state="OPEN",
        is_draft=False,
        review_decision="REVIEW_REQUIRED",
        number=11,
        title="A's PR",
        snoozed="snoozed",
    )
    cache_mod.write_worktree_pr_cache(
        repo_b,
        state="OPEN",
        is_draft=False,
        review_decision="REVIEW_REQUIRED",
        number=22,
        title="B's PR",
        snoozed="",
    )
    cache_mod.write_base_distance(repo_a, 3)
    cache_mod.write_base_distance(repo_b, 7)

    def _cells(wt):
        stems = ("pr-num", "pr-snoozed", "base-distance")
        return {s: cache_mod.read_text(cache_mod.cwd_cache(s, wt)) for s in stems}

    # Both sides in one comparison, so a collapsed key prints which repo's
    # values won rather than failing on whichever stem is asserted first.
    assert _cells(repo_a) == {
        "pr-num": "11",
        "pr-snoozed": "snoozed",
        "base-distance": "3",
    }
    assert _cells(repo_b) == {"pr-num": "22", "pr-snoozed": "", "base-distance": "7"}


def test_write_git_state_cache_in_real_repo(_clean_git_env, cache_dir, tmp_path):
    from tests.fixtures import make_git_repo

    repo = make_git_repo(tmp_path, branch="main")
    cache_mod.write_git_state_cache(repo)
    slug = cache_mod._cwd_key(repo)
    assert (cache_dir / f"git-branch-{slug}").read_text() == "main"
    assert (cache_dir / f"git-status-{slug}").read_text() == "0 0 0"
    assert (cache_dir / f"git-sync-{slug}").read_text() == "0 0"


def test_write_git_state_cache_writes_status_counts(
    _clean_git_env, cache_dir, tmp_path
):
    from tests.fixtures import make_git_repo

    repo = make_git_repo(tmp_path, branch="main", status=(2, 0, 3))
    cache_mod.write_git_state_cache(repo)
    slug = cache_mod._cwd_key(repo)
    assert (cache_dir / f"git-status-{slug}").read_text() == "2 0 3"


def test_write_git_state_cache_writes_ahead(_clean_git_env, cache_dir, tmp_path):
    from tests.fixtures import make_git_repo

    repo = make_git_repo(tmp_path, ahead=3)
    cache_mod.write_git_state_cache(repo)
    slug = cache_mod._cwd_key(repo)
    assert (cache_dir / f"git-sync-{slug}").read_text() == "3 0"


def test_write_git_state_cache_writes_repo_name(_clean_git_env, cache_dir, tmp_path):
    """The owning repo name rides the git-state writer into the git-repo cell,
    even outside a repo (so a stale value can't survive a cwd leaving a repo)."""
    from tests.fixtures import make_git_repo

    repo = make_git_repo(tmp_path, branch="main")
    cache_mod.write_git_state_cache(repo, "cockpit", "♻️")
    slug = cache_mod._cwd_key(repo)
    assert (cache_dir / f"git-repo-{slug}").read_text() == "cockpit"
    assert (cache_dir / f"git-repo-tag-{slug}").read_text() == "♻️"
    # Empty repo_name clears the cell.
    cache_mod.write_git_state_cache(repo, "")
    assert (cache_dir / f"git-repo-{slug}").read_text() == ""
    assert (cache_dir / f"git-repo-tag-{slug}").read_text() == ""


def test_republish_pr_caches_from_disk_rewrites_flat_cells(json_cache):
    """Daemon-side fast-tick republisher: walks the per-PR JSON snapshots and
    re-writes pr-state / pr-num / pr-title / pr-muted / pr-checks. Replaces
    the old renderer-spawned `*-refresh` path."""

    # Write a PR JSON snapshot first (daemon side).
    pr = _pr(
        ci="failed:lint",
        review_decision="APPROVED",
        number=42,
        title="Fix it",
        unaddressed=2,
        total_from_others=5,
    )
    wt = _wt()
    pref = NudgePref(muted=True)
    cache_mod.write_pr_cache("testrepo", pr, wt, pref)

    # Wipe the flat cells to simulate an OS tmpdir cleanup, then republish.
    for stem in (
        "pr-state",
        "pr-num",
        "pr-title",
        "pr-muted",
        "pr-checks",
        "pr-comments",
        "pr-comments-total",
        "pr-nudge",
    ):
        cache_mod.cwd_cache(stem, _WT_PATH).unlink(missing_ok=True)
    cache_mod.republish_pr_caches_from_disk({})

    flat = cache_mod.FLAT_CACHE_DIR
    assert (flat / f"pr-state-{_KEY}").read_text() == "APPROVED"
    assert (flat / f"pr-num-{_KEY}").read_text() == "42"
    assert (flat / f"pr-title-{_KEY}").read_text() == "Fix it"
    assert (flat / f"pr-muted-{_KEY}").read_text() == "muted"
    assert (flat / f"pr-checks-{_KEY}").read_text() == "✗"
    assert (flat / f"pr-comments-{_KEY}").read_text() == "2"
    assert (flat / f"pr-comments-total-{_KEY}").read_text() == "5"
    # unaddressed=2 → primary_issue "comments" → nudge_issue "comments".
    assert (flat / f"pr-nudge-{_KEY}").read_text() == "comments"


def test_pr_payload_carries_base_for_the_stack_indent(json_cache):
    # The TUI indents a stacked row off the `pr-base` cell, so the base has to
    # survive in the JSON snapshot the fast tick republishes from.

    payload = cache_mod.write_pr_cache("testrepo", _pr(base="khivi/root"), _wt())
    assert payload["base"] == "khivi/root"

    cache_mod.cwd_cache("pr-base", _WT_PATH).unlink(missing_ok=True)
    cache_mod.republish_pr_caches_from_disk({})
    assert cache_mod.cwd_cache("pr-base", _WT_PATH).read_text() == "khivi/root"


def test_republish_pr_caches_no_cache_dir_is_noop(tmp_path, monkeypatch):
    """No JSON snapshots → republisher is a no-op (doesn't crash)."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path / "nope"))
    import cockpit.lib.config as cockpit_config

    importlib.reload(cockpit_config)
    importlib.reload(cache_mod)
    cache_mod.republish_pr_caches_from_disk({})


def test_write_git_state_cache_outside_repo_writes_empty(
    _clean_git_env, cache_dir, tmp_path
):
    """Empty branch (not a repo) must write empty cells, not skip — so a
    cached value from a previous cwd state can't survive."""
    slug = cache_mod._cwd_key(tmp_path)
    # Pre-seed stale data so we can assert it gets cleared.
    (cache_dir / f"git-branch-{slug}").write_text("stale-branch")
    (cache_dir / f"git-status-{slug}").write_text("9 9 9")
    (cache_dir / f"git-sync-{slug}").write_text("9 9")
    cache_mod.write_git_state_cache(tmp_path)
    assert (cache_dir / f"git-branch-{slug}").read_text() == ""
    assert (cache_dir / f"git-status-{slug}").read_text() == ""
    assert (cache_dir / f"git-sync-{slug}").read_text() == ""


# ── write_pr_cache pill round-trip (lib.cache) ─────────────────────────────


def test_write_pr_cache_includes_pills(json_cache):
    pr = _pr(ci="failed:lint", review_decision="APPROVED")
    wt = _wt(dirty=2)
    payload = cache_mod.write_pr_cache("testrepo", pr, wt)

    assert "pills" in payload
    kinds = [p["kind"] for p in payload["pills"]]
    assert kinds == ["wip", "ci_failed", "approved", "pr"]

    on_disk = cache_mod.find_pr_payload("khivi/feature", repo_name="testrepo")
    assert on_disk is not None
    assert [p["kind"] for p in on_disk["pills"]] == kinds


# ── muted (pr-muted flat cell + JSON field) ────────────────────────────────


def test_muted_payload_helper_serializes_pref():
    assert cache_mod.muted_payload(None) == ""
    assert cache_mod.muted_payload(NudgePref()) == ""
    assert cache_mod.muted_payload(NudgePref(muted=True)) == "muted"


def test_write_worktree_pr_cache_writes_muted_cell(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=1,
        title="t",
        muted="muted",
    )
    assert (cache_dir / f"pr-muted-{_KEY}").read_text() == "muted"


def test_write_worktree_pr_cache_unmute_clears_cell(cache_dir):
    # First write a muted state, then an unmuted one — cell must clear.
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=1,
        title="t",
        muted="ci,comments",
    )
    assert (cache_dir / f"pr-muted-{_KEY}").read_text() == "ci,comments"
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=1,
        title="t",
    )
    assert (cache_dir / f"pr-muted-{_KEY}").read_text() == ""


def test_refresh_pr_data_copies_muted_from_json(cache_dir):
    payload = {
        "state": "OPEN",
        "isDraft": False,
        "review": "",
        "number": 7,
        "title": "x",
        "muted": "muted",
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/feat")
    assert (cache_dir / f"pr-muted-{_KEY}").read_text() == "muted"


def test_refresh_pr_data_clears_muted_on_no_pr(cache_dir):
    # Pre-seed a muted cell to ensure the no-PR branch wipes it.
    (cache_dir / f"pr-muted-{_KEY}").write_text("muted")
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=None):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/gone")
    assert (cache_dir / f"pr-muted-{_KEY}").read_text() == ""


def test_write_pr_cache_bakes_muted_into_json(json_cache):
    pr = _pr()
    wt = _wt()
    pref = NudgePref(muted=True)
    payload = cache_mod.write_pr_cache("testrepo", pr, wt, pref)
    assert payload["muted"] == "muted"
    assert payload["pills"][0]["kind"] == "muted"


def test_write_pr_cache_bakes_total_into_json(tmp_path, monkeypatch):
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    import cockpit.lib.config as cockpit_config

    importlib.reload(cockpit_config)
    importlib.reload(cache_mod)

    pr = _pr(unaddressed=2, total_from_others=5)
    payload = cache_mod.write_pr_cache("testrepo", pr)
    assert payload["unaddressed"] == 2
    assert payload["total"] == 5


def test_write_pr_cache_bakes_nudge_issue_into_json(tmp_path, monkeypatch):
    """The JSON snapshot carries `PR.nudge_issue` so the fast-tick republish can
    repopulate `pr-nudge` without recomputing the model's issue logic."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    import cockpit.lib.config as cockpit_config

    importlib.reload(cockpit_config)
    importlib.reload(cache_mod)

    # OPEN + failing CI (no comments/conflicts) → actionable "ci".
    failing = cache_mod.write_pr_cache("testrepo", _pr(ci="failed:lint"))
    assert failing["nudge"] == "ci"

    # MERGED + failing CI → not actionable (state gate), so "".
    merged = cache_mod.write_pr_cache(
        "testrepo",
        _pr(number=2, branch="khivi/merged", ci="failed:lint", state="MERGED"),
    )
    assert merged["nudge"] == ""

    # A coworker's PR is never actionable for me, so the 🔔 cell stays empty and
    # can't disagree with the (suppressed) nudge.
    coworker = cache_mod.write_pr_cache(
        "testrepo",
        _pr(number=3, branch="alice/feat", ci="failed:lint", mine=False),
        other_author="alice",
    )
    assert coworker["nudge"] == ""


def test_write_pr_cache_without_worktree(tmp_path, monkeypatch):
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    import cockpit.lib.config as cockpit_config

    importlib.reload(cockpit_config)
    importlib.reload(cache_mod)

    pr = _pr(ci="failed:lint")
    payload = cache_mod.write_pr_cache("testrepo", pr)

    assert "pills" in payload
    # Without wt, no rebase/merge/wip pills appear.
    kinds = [p["kind"] for p in payload["pills"]]
    assert "wip" not in kinds
    assert "ci_failed" in kinds


# ── reused-branch dedup (find_pr_payload / republish / prune) ──────────────
#
# A branch reused across PRs (old PR merged, new PR opened from the same head)
# leaves two `{repo}__pr-{N}.json` files carrying the same `branch`. The flat
# render cells are keyed by branch only, and `_iter_cache` glob order is
# undefined — so the footer would otherwise show whichever number the
# filesystem yielded first. These tests pin the deterministic winner.


@pytest.fixture
def json_cache(tmp_path, monkeypatch):
    """Redirect both the per-PR JSON cache (COCKPIT_HOME/cache) and the flat
    cache to tmpdirs; yield the JSON cache dir. Mirrors the reload pattern the
    other COCKPIT_HOME tests use."""
    import importlib

    monkeypatch.setenv("COCKPIT_HOME", str(tmp_path))
    import cockpit.lib.config as cockpit_config

    importlib.reload(cockpit_config)
    importlib.reload(cache_mod)
    cache_mod.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    flat = tmp_path / "flat"
    flat.mkdir()
    monkeypatch.setattr(cache_mod, "FLAT_CACHE_DIR", flat)
    return cache_mod.CACHE_DIR


def _snapshot(json_dir: Path, repo: str, number: int, branch: str, **fields) -> Path:
    import json

    payload = {
        "number": number,
        "branch": branch,
        "state": "OPEN",
        "isDraft": False,
        "review": "",
        "ci": "passed",
        "title": "t",
        "updatedAt": "",
        "unaddressed": 0,
        "muted": "",
        "cwd": str(_WT_PATH),
    }
    payload.update(fields)
    path = json_dir / f"{repo.replace('/', '_')}__pr-{number}.json"
    path.write_text(json.dumps(payload))
    return path


def test_pr_payload_rank_orders_open_then_recency_then_number():
    open_old = {"state": "OPEN", "updatedAt": "2024-01-01", "number": 5}
    open_new = {"state": "OPEN", "updatedAt": "2024-06-01", "number": 3}
    merged_new = {"state": "MERGED", "updatedAt": "2025-01-01", "number": 99}
    rank = cache_mod._pr_payload_rank
    # OPEN beats MERGED even when MERGED is newer / higher-numbered.
    assert rank(open_old) > rank(merged_new)
    # Among OPEN, newer updatedAt wins.
    assert rank(open_new) > rank(open_old)


def test_find_pr_payload_prefers_open_over_merged(json_cache):
    # MERGED #91 and OPEN #126 share the branch; OPEN must win regardless of
    # which file the glob yields first.
    _snapshot(json_cache, "cockpit", 91, "khivi/side", state="MERGED")
    _snapshot(json_cache, "cockpit", 126, "khivi/side", state="OPEN")
    payload = cache_mod.find_pr_payload("khivi/side", repo_name="cockpit")
    assert payload is not None
    assert payload["number"] == 126


def test_find_pr_payload_prefers_newer_when_same_state(json_cache):
    _snapshot(json_cache, "cockpit", 5, "khivi/side", updatedAt="2025-03-01")
    _snapshot(json_cache, "cockpit", 6, "khivi/side", updatedAt="2025-05-01")
    _snapshot(json_cache, "cockpit", 7, "khivi/side", updatedAt="2025-01-01")
    payload = cache_mod.find_pr_payload("khivi/side", repo_name="cockpit")
    assert payload is not None
    assert payload["number"] == 6  # newest updatedAt


def test_load_pr_payloads_by_branch_matches_find_pr_payload(json_cache):
    """The one-pass map must pick the same per-branch winner find_pr_payload
    does — OPEN over MERGED on a reused branch — across multiple branches, and
    must scope to the requested repo only."""
    _snapshot(json_cache, "cockpit", 91, "khivi/side", state="MERGED")
    _snapshot(json_cache, "cockpit", 126, "khivi/side", state="OPEN")
    _snapshot(json_cache, "cockpit", 200, "khivi/other", state="OPEN")
    _snapshot(json_cache, "elsewhere", 1, "khivi/side", state="OPEN")

    by_branch = cache_mod.load_pr_payloads_by_branch("cockpit")

    assert set(by_branch) == {"khivi/side", "khivi/other"}
    assert by_branch["khivi/side"]["number"] == 126  # OPEN beats MERGED #91
    assert by_branch["khivi/other"]["number"] == 200
    # Per-branch winners agree with the per-call lookup.
    for branch, payload in by_branch.items():
        assert payload == cache_mod.find_pr_payload(branch, repo_name="cockpit")


def test_republish_picks_winner_for_reused_branch(json_cache):
    _snapshot(json_cache, "cockpit", 91, "khivi/side", state="MERGED")
    _snapshot(json_cache, "cockpit", 126, "khivi/side", state="OPEN", review="APPROVED")
    cache_mod.republish_pr_caches_from_disk({})
    flat = cache_mod.FLAT_CACHE_DIR
    assert (flat / f"pr-num-{_KEY}").read_text() == "126"
    assert (flat / f"pr-state-{_KEY}").read_text() == "APPROVED"


def test_republish_keeps_two_repos_on_one_branch_apart(json_cache):
    """Two repos each holding a worktree on `khivi/ci-gatekeeper`: the republish
    dedups per worktree, not per branch, so neither repo's cells are overwritten
    by the other's snapshot."""
    other = Path("/tmp/wt-other")
    _snapshot(json_cache, "repoA", 82, "khivi/ci-gatekeeper", state="OPEN")
    _snapshot(
        json_cache,
        "repoB",
        20,
        "khivi/ci-gatekeeper",
        state="OPEN",
        cwd=str(other),
    )
    cache_mod.republish_pr_caches_from_disk({})
    flat = cache_mod.FLAT_CACHE_DIR
    assert (flat / f"pr-num-{_KEY}").read_text() == "82"
    assert (flat / f"pr-num-{cache_mod._cwd_key(other)}").read_text() == "20"


@pytest.mark.covers("cache.no-worktree-no-cells~1")
def test_republish_skips_a_pr_with_no_worktree(json_cache):
    """No worktree → no row, no session, nowhere to key a cell. The JSON
    snapshot is still written; only the flat republish sits it out."""
    snapshot = _snapshot(json_cache, "cockpit", 5, "khivi/remote-only", cwd="")
    cache_mod.republish_pr_caches_from_disk({})
    assert not any(cache_mod.FLAT_CACHE_DIR.glob("pr-num-*"))
    assert snapshot.exists()
    served = cache_mod.find_pr_payload("khivi/remote-only", "cockpit")
    assert served is not None and served["number"] == 5


@pytest.mark.covers("cache.stale-stamp~1")
def test_republish_clears_a_stamp_the_worktree_has_left(json_cache):
    """A coworker's branch checked out in the primary checkout, then left: no
    worktree tracks it any more, so nothing rewrites its stamp, and the row on
    `main` kept showing that PR while `p` found none for `main`."""
    _snapshot(json_cache, "cockpit", 7, "coworker/fix")
    cache_mod.cwd_cache("pr-num", _WT_PATH).write_text("7")
    cache_mod.republish_pr_caches_from_disk({str(_WT_PATH): "main"})
    assert cache_mod.cwd_cache("pr-num", _WT_PATH).read_text() == ""
    assert cache_mod.cwd_cache("pr-title", _WT_PATH).read_text() == ""


@pytest.mark.covers("cache.stale-stamp~1")
def test_republish_prefers_the_held_branch_over_a_higher_ranked_stale_stamp(
    json_cache,
):
    _snapshot(json_cache, "cockpit", 7, "coworker/fix", updatedAt="2030-01-01")
    _snapshot(json_cache, "cockpit", 3, "khivi/feature", updatedAt="2020-01-01")
    cache_mod.republish_pr_caches_from_disk({str(_WT_PATH): "khivi/feature"})
    assert cache_mod.cwd_cache("pr-num", _WT_PATH).read_text() == "3"


def test_republish_trusts_the_stamp_of_an_unlisted_worktree(json_cache):
    _snapshot(json_cache, "cockpit", 7, "coworker/fix")
    cache_mod.republish_pr_caches_from_disk({})
    assert cache_mod.cwd_cache("pr-num", _WT_PATH).read_text() == "7"


@pytest.mark.covers("cache.stale-stamp~1")
def test_find_pr_payload_for_cwd_skips_a_stamp_for_another_branch(json_cache):
    _snapshot(json_cache, "cockpit", 7, "coworker/fix")
    assert cache_mod.find_pr_payload_for_cwd(_WT_PATH, "main") is None
    served = cache_mod.find_pr_payload_for_cwd(_WT_PATH, "coworker/fix")
    assert served is not None and served["number"] == 7


@pytest.mark.covers("cache.stamp-fallback~1")
def test_find_pr_payload_for_cwd_falls_back_only_to_unstamped_snapshots(
    json_cache, tmp_path
):
    """Two repos each with a `fix` worktree: repo B's PR is stamped with B's
    worktree, so A's worktree must not borrow it — the fast tick blanks A's
    row, and the two readers would disagree."""
    _snapshot(json_cache, "repoB", 20, "fix", cwd=str(tmp_path / "repoB-fix"))
    assert cache_mod.find_pr_payload_for_cwd(_WT_PATH, "fix") is None

    _snapshot(json_cache, "repoA", 5, "fix", cwd="")
    served = cache_mod.find_pr_payload_for_cwd(_WT_PATH, "fix")
    assert served is not None and served["number"] == 5


@pytest.mark.covers("pr-list.one-per-branch~2")
def test_prune_superseded_drops_loser_keeps_winner(json_cache):
    merged = _snapshot(json_cache, "cockpit", 91, "khivi/side", state="MERGED")
    live = _snapshot(json_cache, "cockpit", 126, "khivi/side", state="OPEN")
    pruned = cache_mod.prune_superseded_pr_caches("cockpit")
    assert pruned == [merged]
    assert not merged.exists()
    assert live.exists()


@pytest.mark.covers("cache.prune-closed~1")
def test_prune_closed_drops_only_absent_prs_on_no_worktree(json_cache):
    live = _snapshot(json_cache, "cockpit", 1, "khivi/live")
    on_wt = _snapshot(json_cache, "cockpit", 2, "khivi/wt", state="MERGED")
    frozen = _snapshot(json_cache, "cockpit", 3, "release", state="OPEN")
    other = _snapshot(json_cache, "beta", 3, "release", state="OPEN")
    pruned = cache_mod.prune_closed_pr_caches("cockpit", {1}, {"khivi/wt"})
    assert pruned == [frozen]
    assert live.exists() and on_wt.exists() and other.exists()


def test_prune_superseded_keeps_lone_snapshot(json_cache):
    # A merged PR with no reused-branch sibling must survive — find_pr_payload
    # still serves it until the worktree tears down.
    only = _snapshot(json_cache, "cockpit", 91, "khivi/side", state="MERGED")
    assert cache_mod.prune_superseded_pr_caches("cockpit") == []
    assert only.exists()


@pytest.mark.covers("pr-list.one-per-branch~2")
def test_prune_superseded_scoped_to_repo(json_cache):
    # Two repos with the same branch name must not cross-prune.
    a = _snapshot(json_cache, "repoA", 1, "khivi/side", state="MERGED")
    _snapshot(json_cache, "repoA", 2, "khivi/side", state="OPEN")
    b = _snapshot(json_cache, "repoB", 1, "khivi/side", state="MERGED")
    cache_mod.prune_superseded_pr_caches("repoA")
    assert not a.exists()  # superseded within repoA
    assert b.exists()  # repoB untouched (lone snapshot there)


# ── reused-branch suppression (reusedBranch flag → blank PR cells) ─────────
#
# When a merged/closed PR's branch is reused for new local work, the daemon's
# slow tick stamps `reusedBranch: true` on the snapshot (the one place that
# holds the worktree — see cycle._is_reused_branch_merge). Every git-free read
# path trusts the persisted flag and shows no PR.


def test_write_pr_cache_persists_reused_branch_and_head_oid(json_cache):
    pr = _pr(state="MERGED", head_oid="deadbeef")
    payload = cache_mod.write_pr_cache("testrepo", pr, reused_branch=True)
    assert payload["reusedBranch"] is True
    assert payload["headRefOid"] == "deadbeef"
    on_disk = cache_mod.find_pr_payload("khivi/feature", repo_name="testrepo")
    assert on_disk is not None and on_disk["reusedBranch"] is True


def test_write_pr_cache_defaults_reused_branch_false(json_cache):
    payload = cache_mod.write_pr_cache("testrepo", _pr(head_oid="abc"))
    assert payload["reusedBranch"] is False
    assert payload["headRefOid"] == "abc"


def test_write_pr_cache_bakes_other_author(json_cache):
    payload = cache_mod.write_pr_cache("testrepo", _pr(), other_author="octocat")
    assert payload["author"] == "octocat"
    on_disk = cache_mod.find_pr_payload("khivi/feature", repo_name="testrepo")
    assert on_disk is not None and on_disk["author"] == "octocat"


def test_write_pr_cache_defaults_other_author_empty(json_cache):
    # Self-authored PRs (the daemon passes "") leave the field blank.
    assert cache_mod.write_pr_cache("testrepo", _pr())["author"] == ""


def test_clear_pr_flat_cells_empties_all_cells(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="APPROVED",
        number=17,
        title="Hello",
        ci_glyph="✓",
        comments=3,
    )
    cache_mod.clear_pr_flat_cells(_WT_PATH)
    for stem in cache_mod._PR_CELLS:
        assert (cache_dir / f"{stem}-{_KEY}").read_text() == ""


def test_refresh_pr_data_blanks_reused_branch(json_cache):
    _snapshot(
        json_cache, "cockpit", 86, "khivi/side", state="MERGED", reusedBranch=True
    )
    cache_mod.refresh_pr_data(_WT_PATH, "khivi/side")
    flat = cache_mod.FLAT_CACHE_DIR
    assert (flat / f"pr-state-{_KEY}").read_text() == ""
    assert (flat / f"pr-num-{_KEY}").read_text() == ""


def test_refresh_pr_checks_blanks_reused_branch(json_cache):
    _snapshot(
        json_cache,
        "cockpit",
        86,
        "khivi/side",
        state="MERGED",
        ci="failed:1",
        reusedBranch=True,
    )
    cache_mod.refresh_pr_checks(_WT_PATH, "khivi/side")
    assert (cache_mod.FLAT_CACHE_DIR / f"pr-checks-{_KEY}").read_text() == ""


def test_republish_blanks_reused_branch(json_cache):
    # The lone snapshot for the branch is a reused-branch merge → all cells blank,
    # so an OS-tmpdir-wipe recovery never resurrects the merged state.
    _snapshot(
        json_cache, "cockpit", 86, "khivi/side", state="MERGED", reusedBranch=True
    )
    cache_mod.republish_pr_caches_from_disk({})
    flat = cache_mod.FLAT_CACHE_DIR
    assert (flat / f"pr-num-{_KEY}").read_text() == ""
    assert (flat / f"pr-state-{_KEY}").read_text() == ""


def test_republish_open_pr_wins_over_reused_merged_sibling(json_cache):
    # Reused merged #86 alongside a live OPEN #99 on the same branch: the OPEN
    # snapshot outranks the merged one, so the card shows the open PR, not blank.
    _snapshot(
        json_cache, "cockpit", 86, "khivi/side", state="MERGED", reusedBranch=True
    )
    _snapshot(json_cache, "cockpit", 99, "khivi/side", state="OPEN", review="APPROVED")
    cache_mod.republish_pr_caches_from_disk({})
    flat = cache_mod.FLAT_CACHE_DIR
    assert (flat / f"pr-num-{_KEY}").read_text() == "99"
    assert (flat / f"pr-state-{_KEY}").read_text() == "APPROVED"


# ── pr-base cell (the stack link the TUI indents by) ────────────────────────


def test_write_worktree_pr_cache_writes_base(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=5,
        title="",
        base="khivi/root",
    )
    assert (cache_dir / f"pr-base-{_KEY}").read_text() == "khivi/root"


def test_write_worktree_pr_cache_default_base_empty(cache_dir):
    cache_mod.write_worktree_pr_cache(
        _WT_PATH,
        state="OPEN",
        is_draft=False,
        review_decision="",
        number=5,
        title="",
    )
    assert (cache_dir / f"pr-base-{_KEY}").read_text() == ""


# ── snoozed (pr-snoozed flat cell + JSON field) ──────────────────────────────


def test_snoozed_payload_helper_serializes_pref():
    assert cache_mod.snoozed_payload(None) == ""
    assert cache_mod.snoozed_payload(NudgePref()) == ""
    assert cache_mod.snoozed_payload(NudgePref(snoozed=True)) == "snoozed"
    # Mute and snooze are separate cells — a mute must not populate this one.
    assert cache_mod.snoozed_payload(NudgePref(muted=True)) == ""


def test_write_worktree_pr_cache_writes_and_clears_snoozed_cell(cache_dir):
    def write(**kw):
        cache_mod.write_worktree_pr_cache(
            _WT_PATH,
            state="OPEN",
            is_draft=False,
            review_decision="",
            number=1,
            title="t",
            **kw,
        )

    write(snoozed="snoozed")
    assert (cache_dir / f"pr-snoozed-{_KEY}").read_text() == "snoozed"
    # The daemon's auto-wake clears it on the next tick with no separate path.
    write()
    assert (cache_dir / f"pr-snoozed-{_KEY}").read_text() == ""


def test_refresh_pr_data_copies_snoozed_from_json(cache_dir):
    payload = {
        "state": "OPEN",
        "isDraft": False,
        "review": "",
        "number": 7,
        "title": "x",
        "snoozed": "snoozed",
    }
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=payload):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/feat")
    assert (cache_dir / f"pr-snoozed-{_KEY}").read_text() == "snoozed"


def test_refresh_pr_data_clears_snoozed_on_no_pr(cache_dir):
    (cache_dir / f"pr-snoozed-{_KEY}").write_text("snoozed")
    with patch.object(cache_mod, "find_pr_payload_for_cwd", return_value=None):
        cache_mod.refresh_pr_data(_WT_PATH, "khivi/gone")
    assert (cache_dir / f"pr-snoozed-{_KEY}").read_text() == ""


# ── restamp_pref: the TUI's `m`/`z` keypress lands without a `gh` round-trip ──


def test_restamp_pref_writes_the_cells_and_survives_a_republish(json_cache):
    """Both halves matter: the flat cells so the row repaints on the keypress,
    and the snapshot so the next fast tick's republish doesn't revert them."""
    import json

    flat = cache_mod.FLAT_CACHE_DIR
    _snapshot(json_cache, "cockpit", 7, "khivi/nap")
    cache_mod.restamp_pref("cockpit", 7, _WT_PATH, NudgePref(snoozed=True))

    assert (flat / f"pr-snoozed-{_KEY}").read_text() == "snoozed"
    payload = json.loads((json_cache / "cockpit__pr-7.json").read_text())
    assert payload["snoozed"] == "snoozed"

    cache_mod.republish_pr_caches_from_disk({})
    assert (flat / f"pr-snoozed-{_KEY}").read_text() == "snoozed"


def test_restamp_pref_clears_both_fields_on_wake(json_cache):
    # A snooze supersedes a mute, so waking must clear the pair — leaving 🔇
    # behind would silence the row the wake just un-silenced.
    flat = cache_mod.FLAT_CACHE_DIR
    _snapshot(json_cache, "cockpit", 7, "khivi/nap", muted="muted", snoozed="snoozed")
    cache_mod.restamp_pref("cockpit", 7, _WT_PATH, NudgePref())
    assert (flat / f"pr-snoozed-{_KEY}").read_text() == ""
    assert (flat / f"pr-muted-{_KEY}").read_text() == ""


def test_restamp_pref_without_a_snapshot_is_a_noop(json_cache):
    # Nothing to stamp; the kicked cycle builds the snapshot.
    cache_mod.restamp_pref("cockpit", 7, _WT_PATH, NudgePref(snoozed=True))
    assert not (cache_mod.FLAT_CACHE_DIR / f"pr-snoozed-{_KEY}").exists()


def _read_tree(**labeled_dirs: Path) -> dict[str, bytes]:
    """Flat `{label}/{filename} -> bytes` snapshot of every file directly under
    each given directory, so two directories' cells can't collide in the map."""
    out: dict[str, bytes] = {}
    for label, d in labeled_dirs.items():
        for p in sorted(d.iterdir()):
            if p.is_file():
                out[f"{label}/{p.name}"] = p.read_bytes()
    return out


@pytest.mark.covers("nudge.restamp~1")
def test_restamp_pref_touches_only_its_own_cells(json_cache):
    """`restamp_pref` may touch PR #7's snapshot and that snapshot's own `pr-*`
    cells for one cwd, nothing else. A sibling PR, a second worktree, and
    `pr-checks`/`diff-comments` on the same cwd come out byte-identical."""
    cache_dir = json_cache
    flat = cache_mod.FLAT_CACHE_DIR
    other_wt = Path("/tmp/wt-other")

    _snapshot(cache_dir, "cockpit", 7, "khivi/nap", cwd=str(_WT_PATH))
    # A sibling PR in the same repo, backed by a different worktree — must
    # survive untouched, including its own pr-* cells below.
    _snapshot(cache_dir, "cockpit", 8, "khivi/other", cwd=str(other_wt))

    # Daemon-derived cells: the ordinary republish (writes pr-* + pr-checks for
    # every cached snapshot's cwd) plus a diff-comments write for PR #7's own
    # worktree — a cell restamp_pref's cwd-scoped write path never reaches.
    cache_mod.republish_pr_caches_from_disk({})
    cache_mod.write_diff_comments_cache(_WT_PATH, 3)

    before = _read_tree(cache=cache_dir, flat=flat)
    assert before, "fixture seeded nothing — this assertion would be vacuous"

    cache_mod.restamp_pref("cockpit", 7, _WT_PATH, NudgePref(snoozed=True))

    after = _read_tree(cache=cache_dir, flat=flat)
    changed = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)}

    owned_flat_stems = {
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
    }
    allowed = {"cache/cockpit__pr-7.json"} | {
        f"flat/{stem}-{_KEY}" for stem in owned_flat_stems
    }
    assert changed <= allowed, f"touched cells it doesn't own: {changed - allowed}"
    # And the row-action actually did something — this isn't vacuously true.
    assert "cache/cockpit__pr-7.json" in changed
    assert f"flat/pr-snoozed-{_KEY}" in changed


# ── Per-worktree session cost ───────────────────────────────────────────────


@pytest.fixture
def projects_dir(tmp_path: Path, monkeypatch) -> Path:
    """Redirect `~/.claude/projects` to a tmpdir for one test."""
    pdir = tmp_path / "claude-projects"
    pdir.mkdir()
    monkeypatch.setattr(cache_mod, "CLAUDE_PROJECTS_DIR", pdir)
    return pdir


def _seed_sessions(projects_dir: Path, cache_dir: Path, cwd: Path, costs: dict) -> None:
    """Give `cwd` a Claude Code project dir holding one transcript per sid, and
    a matching `cost-<sid>` cell for each."""
    proj = projects_dir / cache_mod._claude_project_slug(cwd)
    proj.mkdir(parents=True, exist_ok=True)
    for sid, usd in costs.items():
        (proj / f"{sid}.jsonl").write_text("")
        if usd is not None:
            (cache_dir / f"cost-{sid}").write_text(str(usd))


@pytest.mark.parametrize(
    "path,slug",
    [
        # `/` and `.` both collapse to `-`, so a bare repo's dir doubles the dash.
        ("/opt/dev/repo/wt", "-opt-dev-repo-wt"),
        ("/opt/dev/repo/.bare", "-opt-dev-repo--bare"),
        ("/opt/dev/.claude/plugins", "-opt-dev--claude-plugins"),
        # Case is preserved — `Cockpit` and `cockpit` are separate project dirs.
        ("/opt/dev/git/Cockpit", "-opt-dev-git-Cockpit"),
        # Anything else non-alphanumeric collapses too, so an underscore or a
        # space can't leave a character the real directory name doesn't have.
        ("/opt/dev/git/my_repo v2", "-opt-dev-git-my-repo-v2"),
    ],
)
def test_claude_project_slug_matches_claude_codes_layout(path, slug):
    assert cache_mod._claude_project_slug(path) == slug


@pytest.mark.covers("wt-cost.slug~1")
def test_claude_project_slug_is_lossy_so_it_has_no_inverse():
    """`repo.wt` and `repo-wt` share a slug, so no code can recover a path from
    one — the map is only ever walked forwards, worktree path -> directory."""
    slug = cache_mod._claude_project_slug
    assert slug("/opt/dev/repo.wt") == slug("/opt/dev/repo-wt")


def test_worktree_cost_sums_every_session_in_the_worktree(
    projects_dir, cache_dir, tmp_path
):
    wt = tmp_path / "wt"
    wt.mkdir()
    _seed_sessions(projects_dir, cache_dir, wt, {"aaa": 1.5, "bbb": 2.25, "ccc": 0.25})
    # The worktree's total, not just its newest session's.
    assert cache_mod.worktree_cost(wt) == pytest.approx(4.0)


def test_worktree_cost_ignores_sessions_from_other_worktrees(
    projects_dir, cache_dir, tmp_path
):
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    mine.mkdir()
    theirs.mkdir()
    _seed_sessions(projects_dir, cache_dir, mine, {"aaa": 1.0})
    _seed_sessions(projects_dir, cache_dir, theirs, {"bbb": 99.0})
    assert cache_mod.worktree_cost(mine) == pytest.approx(1.0)


def test_worktree_cost_is_zero_with_no_project_dir(projects_dir, cache_dir, tmp_path):
    """A worktree no session ever ran in — the common case for a fresh spawn."""
    assert cache_mod.worktree_cost(tmp_path / "never-used") == 0.0


def test_worktree_cost_skips_sessions_with_no_or_bad_cost_cell(
    projects_dir, cache_dir, tmp_path
):
    wt = tmp_path / "wt"
    wt.mkdir()
    _seed_sessions(projects_dir, cache_dir, wt, {"aaa": 2.0, "bbb": None})
    (cache_dir / "cost-ccc").write_text("not-a-number")
    (projects_dir / cache_mod._claude_project_slug(wt) / "ccc.jsonl").write_text("")
    assert cache_mod.worktree_cost(wt) == pytest.approx(2.0)


def test_write_worktree_cost_cache_round_trips(projects_dir, cache_dir, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    _seed_sessions(projects_dir, cache_dir, wt, {"aaa": 31.5146})
    cache_mod.write_worktree_cost_cache(wt)
    assert cache_mod.read_worktree_cost(wt) == pytest.approx(31.5146)


@pytest.mark.covers("wt-cost.gate~2")
def test_write_worktree_cost_cache_writes_blank_not_zero(
    projects_dir, cache_dir, tmp_path
):
    """A costless worktree gets "" so the reader can't mistake "never reported"
    for a real $0 — the renderer blanks the cell either way."""
    wt = tmp_path / "wt"
    wt.mkdir()
    cache_mod.write_worktree_cost_cache(wt)
    assert cache_mod.cwd_cache("wt-cost", wt).read_text() == ""
    assert cache_mod.read_worktree_cost(wt) == 0.0


def test_worktree_cost_cell_does_not_collide_with_session_cost_cells(
    projects_dir, cache_dir, tmp_path
):
    """`wt-cost-<path>` and `cost-<sid>` share a directory; the stems must not
    let a `cost-*` glob match a worktree total (or vice versa)."""
    wt = tmp_path / "wt"
    wt.mkdir()
    _seed_sessions(projects_dir, cache_dir, wt, {"aaa": 5.0})
    cache_mod.write_worktree_cost_cache(wt)
    assert [p.name for p in cache_dir.glob("cost-*")] == ["cost-aaa"]
    assert len(list(cache_dir.glob("wt-cost-*"))) == 1


def test_write_diff_comments_cache_round_trips(cache_dir, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    cache_mod.write_diff_comments_cache(wt, 3)
    assert cache_mod.cwd_cache("diff-comments", wt).read_text() == "3"


def test_write_diff_comments_cache_writes_blank_not_zero(cache_dir, tmp_path):
    """Matches `wt-cost`'s convention: "" for none pending, never "0", so a
    reader can't confuse "nothing pending" with "cell not yet populated"."""
    wt = tmp_path / "wt"
    wt.mkdir()
    cache_mod.write_diff_comments_cache(wt, 0)
    assert cache_mod.cwd_cache("diff-comments", wt).read_text() == ""


def test_read_worktree_cost_survives_a_corrupt_cell(cache_dir, tmp_path):
    cache_mod.atomic_write(cache_mod.cwd_cache("wt-cost", tmp_path), "garbage")
    assert cache_mod.read_worktree_cost(tmp_path) == 0.0


def test_cost_reporting_available_is_false_with_no_cells(cache_dir):
    assert cache_mod.cost_reporting_available() is False


@pytest.mark.covers("wt-cost.gate~2")
def test_cost_reporting_available_is_false_when_every_session_reports_zero(cache_dir):
    """The gate for a plan/build that writes `total_cost_usd: 0` — the `$`
    column must not appear just because the cells exist."""
    (cache_dir / "cost-aaa").write_text("0.0000")
    (cache_dir / "cost-bbb").write_text("0.0000")
    assert cache_mod.cost_reporting_available() is False


@pytest.mark.covers("wt-cost.gate~2")
def test_cost_reporting_available_is_true_on_one_real_number(cache_dir):
    (cache_dir / "cost-aaa").write_text("0.0000")
    (cache_dir / "cost-bbb").write_text("2.9009")
    assert cache_mod.cost_reporting_available() is True


def test_cost_reporting_available_ignores_worktree_totals(cache_dir, tmp_path):
    """A `wt-cost` cell is cockpit's own derived value; it can't be the evidence
    that Claude Code reports cost, or the gate would latch itself on."""
    cache_mod.atomic_write(cache_mod.cwd_cache("wt-cost", tmp_path), "12.0")
    assert cache_mod.cost_reporting_available() is False


# ── terminal-control sanitization (`strip_control` / `read_text`) ────────────


@pytest.mark.covers("cache.strip-control~1")
def test_read_text_neutralizes_an_escape_sequence_in_a_cell(cache_dir, tmp_path):
    """Cell values are authored by whoever opened the PR. `read_text` is the one
    seam every renderer reads them through, so the escape must not survive it."""
    cell = cache_mod.cwd_cache("pr-title", tmp_path)
    cell.write_text("Fix\x1b]8;;https://evil.example\x1b\\CLICK\x1b]8;;\x1b\\ bug")
    got = cache_mod.read_text(cell)
    assert "\x1b" not in got
    assert got.count("�") == 4  # one per ESC, none for the printable text


def test_strip_control_replaces_rather_than_drops(cache_dir):
    """Width is load-bearing — `_ellipsize` and the table's fixed status slot
    both count codepoints — and a silently-cleaned title reads as authentic."""
    assert len(cache_mod.strip_control("a\x1bb")) == len("a\x1bb")
    assert cache_mod.strip_control("a\x1bb") == "a�b"


def test_strip_control_covers_c1_and_del_but_spares_real_text(cache_dir):
    """0x9b is an alternate CSI on terminals that still decode it. Emoji and
    accented text sit above the C1 block and must pass through untouched."""
    assert cache_mod.strip_control("a\x9bb\x7fc") == "a�b�c"
    assert cache_mod.strip_control("Añô 🔔 ✓") == "Añô 🔔 ✓"


def test_read_text_strips_whitespace_before_sanitizing(cache_dir, tmp_path):
    """Order matters: a trailing newline is ordinary cache formatting, and
    sanitizing first would render it as a visible replacement character."""
    cell = cache_mod.cwd_cache("pr-title", tmp_path)
    cell.write_text("Hello\n")
    assert cache_mod.read_text(cell) == "Hello"


# ── ticket inbox payloads ───────────────────────────────────────────────────
#
# One payload per org bucket, beside the PR snapshots — not a flat cell, since
# every flat cell is keyed by worktree path and an unstarted ticket has none.


def _inbox_ticket(tid="PE-412", **over) -> dict:
    ticket = {
        "id": tid,
        "team": tid.split("-")[0],
        "title": f"Work on {tid}",
        "state": "Todo",
        "url": f"https://linear.app/acme/issue/{tid}",
        "updated_at": "2026-09-09T10:00:00Z",
    }
    ticket.update(over)
    return ticket


def test_ticket_inbox_round_trips(json_cache):
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket()])
    assert [t["id"] for t in cache_mod.read_ticket_inbox("acme")] == ["PE-412"]


def test_ticket_inbox_write_replaces_rather_than_appends(json_cache):
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-1")])
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-2")])
    assert [t["id"] for t in cache_mod.read_ticket_inbox("acme")] == ["PE-2"]


def test_reading_a_missing_inbox_is_empty(json_cache):
    assert cache_mod.read_ticket_inbox("nobody") == []


def test_reading_a_corrupt_inbox_is_empty_not_a_crash(json_cache):
    (json_cache / "acme__tickets.json").write_text("{not json")
    assert cache_mod.read_ticket_inbox("acme") == []
    assert cache_mod.load_ticket_inboxes() == {}


def test_load_ticket_inboxes_returns_every_bucket(json_cache):
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-1")])
    cache_mod.write_ticket_inbox("widgets-co", [_inbox_ticket("WID-2")])
    out = cache_mod.load_ticket_inboxes()
    assert sorted(out) == ["acme", "widgets-co"]
    assert [t["id"] for t in out["acme"]] == ["PE-1"]


def test_an_org_with_a_slash_gets_a_safe_filename(json_cache):
    """A bucket falls back to the repo `name`, which is an `owner/repo` nwo."""
    cache_mod.write_ticket_inbox("acme/widgets", [_inbox_ticket()])
    assert (json_cache / "acme_widgets__tickets.json").is_file()
    assert list(cache_mod.load_ticket_inboxes()) == ["acme/widgets"]


def test_stamp_in_flight_writes_both_values(json_cache):
    """Always written, including False — a conditional stamp would leave a row
    advertising work already underway."""
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-1"), _inbox_ticket("PE-2")])
    cache_mod.stamp_inbox_in_flight({"pe-1"})
    got = {t["id"]: t["in_flight"] for t in cache_mod.read_ticket_inbox("acme")}
    assert got == {"PE-1": True, "PE-2": False}


def test_stamp_in_flight_clears_a_stale_true(json_cache):
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-1", in_flight=True)])
    cache_mod.stamp_inbox_in_flight(set())
    assert cache_mod.read_ticket_inbox("acme")[0]["in_flight"] is False


def test_stamp_in_flight_spans_every_bucket(json_cache):
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-1")])
    cache_mod.write_ticket_inbox("widgets-co", [_inbox_ticket("WID-2")])
    cache_mod.stamp_inbox_in_flight({"pe-1", "wid-2"})
    for bucket in ("acme", "widgets-co"):
        assert cache_mod.read_ticket_inbox(bucket)[0]["in_flight"] is True


def test_stamp_in_flight_survives_a_corrupt_payload(json_cache):
    (json_cache / "broken__tickets.json").write_text("{not json")
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-1")])
    cache_mod.stamp_inbox_in_flight({"pe-1"})
    assert cache_mod.read_ticket_inbox("acme")[0]["in_flight"] is True


def test_delivered_ticket_ids_reads_the_pr_snapshots(json_cache):
    _snapshot(
        json_cache,
        "acme_widgets",
        7,
        "khivi/feature",
        ticket={"tickets": [{"id": "PE-9"}, {"id": "PE-10"}]},
    )
    assert sorted(cache_mod.delivered_ticket_ids()) == ["PE-10", "PE-9"]


def test_delivered_ticket_ids_ignores_a_snapshot_with_no_ticket_block(json_cache):
    _snapshot(json_cache, "acme_widgets", 7, "khivi/feature")
    assert cache_mod.delivered_ticket_ids() == []


# ── delete_pr_caches_for_branch (real files) ────────────────────────────────


def _names(json_cache: Path) -> set[str]:
    return {p.name for p in json_cache.glob("*.json")}


def test_delete_pr_caches_for_branch_removes_only_matching_repo_and_branch(json_cache):
    _snapshot(json_cache, "acme_widgets", 1, "khivi/gone")
    _snapshot(json_cache, "acme_widgets", 2, "khivi/other")
    _snapshot(json_cache, "acme_gadgets", 3, "khivi/gone")

    cache_mod.delete_pr_caches_for_branch("acme/widgets", "khivi/gone")

    assert _names(json_cache) == {
        "acme_widgets__pr-2.json",
        "acme_gadgets__pr-3.json",
    }


def test_delete_pr_caches_for_branch_removes_every_pr_on_the_branch(json_cache):
    _snapshot(json_cache, "acme_widgets", 1, "khivi/reused")
    _snapshot(json_cache, "acme_widgets", 5, "khivi/reused")
    _snapshot(json_cache, "acme_widgets", 6, "khivi/keep")

    cache_mod.delete_pr_caches_for_branch("acme/widgets", "khivi/reused")

    assert _names(json_cache) == {"acme_widgets__pr-6.json"}


def test_delete_pr_caches_for_branch_without_match_is_a_noop(json_cache):
    _snapshot(json_cache, "acme_widgets", 1, "khivi/keep")

    cache_mod.delete_pr_caches_for_branch("acme/widgets", "khivi/missing")
    cache_mod.delete_pr_caches_for_branch("acme/nothing", "khivi/keep")

    assert _names(json_cache) == {"acme_widgets__pr-1.json"}


def test_delete_pr_caches_for_branch_does_not_overmatch_prefix_repo_names(json_cache):
    _snapshot(json_cache, "foo", 1, "khivi/x")
    _snapshot(json_cache, "foo-bar", 2, "khivi/x")

    cache_mod.delete_pr_caches_for_branch("foo", "khivi/x")

    assert _names(json_cache) == {"foo-bar__pr-2.json"}


@pytest.mark.covers("cache.root-before-lookup~1")
def test_warm_all_from_a_subdirectory_reads_the_worktree_snapshot(
    cockpit_repo, json_cache, monkeypatch
):
    root = cockpit_repo.repo.resolve()
    _snapshot(json_cache, "testrepo", 9, "main", cwd=str(root))
    sub = root / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    monkeypatch.setattr(cache_mod, "_seed_transcript_from_project_dir", lambda: None)
    cache_mod.warm_all()
    assert cache_mod.cwd_cache("pr-num", root).read_text() == "9"


def test_write_ports_cache_roundtrips_and_blank_for_none(tmp_path):
    cache_mod.write_ports_cache(tmp_path, [3000, 3001])
    assert cache_mod.read_text(cache_mod.cwd_cache("ports", tmp_path)) == "3000 3001"
    cache_mod.write_ports_cache(tmp_path, [])
    assert cache_mod.read_text(cache_mod.cwd_cache("ports", tmp_path)) == ""


@pytest.mark.covers("tui.output-escapes~1")
def test_strip_control_keep_sgr_keeps_colour_lines_and_tabs_only():
    s = "\x1b[1;32mok\x1b[0m\n\tx\x1b]0;title\x07\x1b[2J\x9b"
    out = cache_mod.strip_control_keep_sgr(s)
    assert out == "\x1b[1;32mok\x1b[0m\n\tx\ufffd]0;title\ufffd\ufffd[2J\ufffd"


# ── repo key carries the owner: same-named repos never share files ───────────


@pytest.mark.covers("cache.repo-key-owner~1")
def test_same_named_repos_in_two_orgs_keep_separate_snapshots(json_cache):
    a = cache_mod.write_pr_cache(
        "orgA/api", _pr(number=12, branch="feat", state="MERGED"), _wt()
    )
    b = cache_mod.write_pr_cache(
        "orgB/api", _pr(number=12, branch="feat", state="OPEN"), _wt()
    )
    assert a is not None and b is not None
    found_a = cache_mod.find_pr_payload("feat", "orgA/api")
    found_b = cache_mod.find_pr_payload("feat", "orgB/api")
    assert found_a is not None and found_a["state"] == "MERGED"
    assert found_b is not None and found_b["state"] == "OPEN"
    cache_mod.prune_closed_pr_caches("orgA/api", set(), set())
    assert cache_mod.find_pr_payload("feat", "orgB/api") is not None


@pytest.mark.covers("cache.repo-key-owner~1")
def test_bare_name_snapshots_are_dropped_and_owner_ones_kept(json_cache):
    cache_mod.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    old = cache_mod.CACHE_DIR / "api__pr-1.json"
    old.write_text('{"number": 1, "branch": "feat", "state": "OPEN"}')
    new = cache_mod.CACHE_DIR / "orgA_api__pr-1.json"
    new.write_text('{"number": 1, "branch": "feat", "state": "MERGED"}')
    cache_mod.drop_bare_name_pr_caches("orgA", "api")
    assert not old.exists() and new.exists()


def test_pr_payload_rank_treats_a_junk_number_as_zero():
    assert cache_mod._pr_payload_rank({"state": "OPEN", "number": "x"}) == (1, "", 0)


def test_branchless_snapshot_is_never_a_winner_or_pruned(json_cache):
    import json

    strays = [json_cache / f"cockpit__pr-{n}.json" for n in (8, 9)]
    for n, stray in zip((8, 9), strays, strict=True):
        stray.write_text(json.dumps({"number": n, "state": "MERGED"}))
    _snapshot(json_cache, "cockpit", 10, "khivi/side")
    assert set(cache_mod.load_pr_payloads_by_branch("cockpit")) == {"khivi/side"}
    assert cache_mod.prune_superseded_pr_caches("cockpit") == []
    assert all(s.exists() for s in strays)


def test_stamp_in_flight_skips_a_malformed_inbox_and_stamps_the_rest(json_cache):
    import json

    bad = json_cache / "broken__tickets.json"
    bad.write_text(json.dumps({"tickets": None}))
    cache_mod.write_ticket_inbox("acme", [_inbox_ticket("PE-1")])
    cache_mod.stamp_inbox_in_flight({"pe-1"})
    assert cache_mod.read_ticket_inbox("acme")[0]["in_flight"] is True
    assert json.loads(bad.read_text()) == {"tickets": None}


def test_atomic_write_failure_keeps_the_old_file_and_no_tmp(cache_dir, monkeypatch):
    target = cache_dir / "cell"
    target.write_text("old")

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(cache_mod.os, "fdopen", boom)
    with pytest.raises(OSError, match="disk full"):
        cache_mod.atomic_write(target, "new")
    assert target.read_text() == "old"
    assert [p.name for p in cache_dir.iterdir()] == ["cell"]


def test_cost_reporting_available_skips_a_non_numeric_cell(cache_dir):
    (cache_dir / "cost-aaa").write_text("n/a")
    assert cache_mod.cost_reporting_available() is False
    (cache_dir / "cost-bbb").write_text("1.50")
    assert cache_mod.cost_reporting_available() is True


def test_refreshers_write_nothing_without_a_branch(cache_dir, tmp_path):
    cache_mod.refresh_pr_data(tmp_path, "")
    cache_mod.refresh_pr_checks(tmp_path, "")
    assert list(cache_dir.iterdir()) == []


def test_seed_transcript_picks_the_newest_session_log(
    cache_dir, projects_dir, tmp_path, monkeypatch
):
    # `_` and a space are where a hand-built slug diverges from Claude Code's.
    work = tmp_path / "my_repo v2"
    work.mkdir()
    monkeypatch.chdir(work)
    proj = projects_dir / cache_mod._claude_project_slug(Path.cwd())
    proj.mkdir()
    old, new = proj / "a.jsonl", proj / "b.jsonl"
    old.write_text("")
    new.write_text("")
    os.utime(old, (1, 1))
    cache_mod._seed_transcript_from_project_dir()
    assert cache_mod.session_cache("transcript-path", None).read_text() == str(new)


def test_seed_transcript_writes_nothing_without_sessions(
    cache_dir, projects_dir, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    cache_mod._seed_transcript_from_project_dir()
    (projects_dir / cache_mod._claude_project_slug(Path.cwd())).mkdir()
    cache_mod._seed_transcript_from_project_dir()
    assert list(cache_dir.iterdir()) == []
