"""Spec-claiming tests for specs/git.md, driven through real git on tmp_path."""

import subprocess

import pytest

import cockpit.lib.git as gitlib
from tests.fixtures import _behind_main, _commit, _run


@pytest.mark.covers("git.ff.default-only~2")
def test_ff_moves_clean_default_branch_worktree(cockpit_repo):
    wt = _behind_main(cockpit_repo)
    before = _run(cockpit_repo.repo, "rev-parse", "HEAD")
    moved = gitlib.ff_default_branch_worktrees(cockpit_repo.repo, [wt], default="main")
    assert [(w.path, n) for w, n in moved] == [(cockpit_repo.repo, 1)]
    assert _run(cockpit_repo.repo, "rev-parse", "HEAD") != before
    assert (cockpit_repo.repo / "ahead.txt").exists()


@pytest.mark.covers("git.ff.default-only~2")
def test_ff_skips_off_default_branch_worktree(cockpit_repo, tmp_path):
    repo = cockpit_repo.repo
    main_wt = _behind_main(cockpit_repo)
    # `feature` must be fetchable and behind `origin/feature`, so only the branch filter skips it.
    feat_path = tmp_path / "feature-wt"
    _run(repo, "worktree", "add", "-b", "feature", str(feat_path), "HEAD")
    _commit(feat_path, "feat-ahead.txt")
    _run(feat_path, "push", "-q", "origin", "feature")
    _run(feat_path, "reset", "-q", "--hard", "HEAD~1")
    feat = gitlib.Worktree(path=feat_path, branch="feature")
    feat_before = _run(feat_path, "rev-parse", "HEAD")

    moved = gitlib.ff_default_branch_worktrees(repo, [feat, main_wt], default="main")

    assert [w.path for w, _ in moved] == [repo]  # default moved: not vacuous
    assert _run(feat_path, "rev-parse", "HEAD") == feat_before
    assert not (feat_path / "feat-ahead.txt").exists()


@pytest.mark.covers("git.ff.default-only~2")
def test_ff_skips_dirty_default_branch_worktree(cockpit_repo, tmp_path):
    repo = cockpit_repo.repo
    clean = _behind_main(cockpit_repo)
    # A second worktree on a detached HEAD cannot share branch main; use a clone instead.
    other = tmp_path / "other"
    _run(tmp_path, "clone", "-q", "-b", "main", str(cockpit_repo.origin), str(other))
    _run(other, "reset", "--hard", "HEAD~1")
    dirty = gitlib.Worktree(path=other, branch="main", dirty_count=1)
    dirty_before = _run(other, "rev-parse", "HEAD")

    moved = gitlib.ff_default_branch_worktrees(repo, [dirty, clean], default="main")

    assert [w.path for w, _ in moved] == [repo]  # clean one moved: not vacuous
    assert _run(other, "rev-parse", "HEAD") == dirty_before
    assert not (other / "ahead.txt").exists()


@pytest.mark.covers("git.nonzero-returns~1")
def test_git_nonzero_exit_is_returned_not_raised(cockpit_repo):
    result = gitlib._git(cockpit_repo.repo, "rev-parse", "--verify", "no-such-ref")
    assert result.returncode != 0
    assert (
        result.returncode
        == subprocess.run(
            [
                "git",
                "-C",
                str(cockpit_repo.repo),
                "rev-parse",
                "--verify",
                "no-such-ref",
            ],
            capture_output=True,
        ).returncode
    )


@pytest.mark.covers("git.require~1")
def test_require_git_without_git_exits_2_with_hint(monkeypatch, tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(SystemExit) as exc:
        gitlib.require_git()
    assert exc.value.code == 2
    assert "git" in capsys.readouterr().err.lower()
