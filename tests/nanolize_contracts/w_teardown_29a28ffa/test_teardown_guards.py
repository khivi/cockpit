import pytest

from cockpit import close
from cockpit.lib import run
from cockpit.orchestrators.teardown import (
    TeardownRequest,
    probe_blockers,
    resolve_pr_state,
    teardown,
    worktree_state_blockers,
)


def git(cwd, *args):
    run(
        [
            "git",
            "-C",
            str(cwd),
            "-c",
            "user.email=t@example.com",
            "-c",
            "user.name=T",
            *args,
        ]
    )


@pytest.fixture
def clone(tmp_path):
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    work = tmp_path / "work"
    run(["git", "init", "-q", "--bare", "-b", "main", str(origin)])
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    (seed / "a.txt").write_text("a\n")
    git(seed, "add", ".")
    git(seed, "commit", "-q", "-m", "init")
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "-q", "origin", "main")
    run(["git", "clone", "-q", str(origin), str(work)])
    return work


def test_clean_checkout_has_no_blockers(clone):
    assert worktree_state_blockers(clone, branch="main") == []


def test_none_and_missing_path_have_no_blockers(tmp_path):
    assert worktree_state_blockers(None) == []
    assert worktree_state_blockers(tmp_path / "gone", branch="x") == []


def test_dirty_is_hard_even_when_merged_or_primary(clone):
    (clone / "new.txt").write_text("x")
    (clone / "a.txt").write_text("changed")
    for kw in ({}, {"pr_merged": True}, {"is_primary": True}):
        assert worktree_state_blockers(clone, branch="main", **kw) == [
            "2 uncommitted file(s)"
        ]


def test_unlanded_commit_blocks_unless_merged_or_primary(clone):
    git(clone, "checkout", "-q", "-b", "feat")
    (clone / "b.txt").write_text("b")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "work")
    assert worktree_state_blockers(clone, branch="feat") == ["1 unlanded commit(s)"]
    assert worktree_state_blockers(clone, branch="feat", is_mine=False) == [
        "1 unlanded commit(s)"
    ]
    assert worktree_state_blockers(clone, branch="feat", pr_merged=True) == []
    assert worktree_state_blockers(clone, branch="feat", is_primary=True) == []


def test_pushed_foreign_branch_closes_but_own_pushed_branch_holds(clone):
    git(clone, "checkout", "-q", "-b", "feat")
    (clone / "b.txt").write_text("b")
    git(clone, "add", ".")
    git(clone, "commit", "-q", "-m", "work")
    git(clone, "push", "-q", "origin", "feat")
    git(clone, "fetch", "-q", "origin")
    assert worktree_state_blockers(clone, branch="feat", is_mine=False) == []
    assert worktree_state_blockers(clone, branch="feat", is_mine=True) == [
        "1 unlanded commit(s)"
    ]


def test_resolve_pr_state_without_inputs_is_empty(tmp_path):
    assert resolve_pr_state(None, None, None) == ("", None)
    assert resolve_pr_state(tmp_path / "gone", "feat", None) == ("", None)


def test_probe_blockers_reports_dirty_then_clears(clone):
    assert probe_blockers(clone, None, None) == []
    (clone / "x").write_text("1")
    assert probe_blockers(clone, None, None) == ["1 uncommitted file(s)"]
    (clone / "x").unlink()
    assert probe_blockers(clone, None, None) == []


def test_dry_teardown_refuses_dirty(clone):
    (clone / "x").write_text("1")
    req = TeardownRequest(ref="ws:1", worktree_path=clone, repo_path=clone)
    assert teardown(req, dry=True) == (False, ["1 uncommitted file(s)"])
    assert (clone / "x").exists()


def test_dry_teardown_forced_still_refuses_dirty(clone):
    (clone / "x").write_text("1")
    req = TeardownRequest(ref="ws:1", worktree_path=clone, repo_path=clone, forced=True)
    assert teardown(req, dry=True) == (False, ["1 uncommitted file(s)"])


def test_dry_teardown_ok_prints_and_changes_nothing(clone, capsys):
    req = TeardownRequest(
        ref="ws:9", name="nm", worktree_path=clone, repo_path=clone, branch="main"
    )
    assert teardown(req, dry=True) == (True, [])
    out = capsys.readouterr().out
    assert (
        "[dry] teardown" in out
        and "nm" in out
        and "(ws:9)" in out
        and "branch=main" in out
    )
    assert (clone / ".git").exists()
    assert teardown(req, dry=True) == (True, [])


def test_dry_teardown_with_only_ref_uses_ref_label(capsys):
    assert teardown(TeardownRequest(ref="ws:3"), dry=True) == (True, [])
    assert "ws:3 (ws:3)" in capsys.readouterr().out


def test_close_unknown_query_returns_one(capsys):
    assert close.main(["no-such-branch-xyz-123"]) == 1
    assert (
        "cockpit close: no configured worktree at 'no-such-branch-xyz-123'"
        in capsys.readouterr().err
    )


def test_close_rejects_unknown_option():
    with pytest.raises(SystemExit) as e:
        close.main(["--bogus"])
    assert e.value.code == 2


def test_close_help_exits_zero_and_lists_options(capsys):
    with pytest.raises(SystemExit) as e:
        close.main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "--dry-run" in out and "--force" in out
