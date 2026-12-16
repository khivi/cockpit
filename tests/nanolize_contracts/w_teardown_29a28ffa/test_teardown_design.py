import pytest

from cockpit.close import main as close_main
from cockpit.orchestrators.teardown import (
    TeardownRequest,
    probe_blockers,
    resolve_pr_state,
    teardown,
    worktree_state_blockers,
)

UNVERIFIED = ["could not verify commit state"]


def test_state_blockers_missing_paths_are_clean(tmp_path):
    assert worktree_state_blockers(None) == []
    assert worktree_state_blockers(tmp_path / "nope", branch="x") == []


def test_state_blockers_non_git_dir_cannot_verify(tmp_path):
    assert worktree_state_blockers(tmp_path, branch="main") == UNVERIFIED
    assert worktree_state_blockers(tmp_path, pr_merged=True) == UNVERIFIED
    assert worktree_state_blockers(tmp_path, is_primary=True) == UNVERIFIED


def test_probe_blockers(tmp_path):
    assert probe_blockers(None, None, None) == []
    assert probe_blockers(tmp_path, "main", None) == UNVERIFIED


def test_resolve_pr_state_unknown_without_inputs():
    assert resolve_pr_state(None, None, None) == ("", None)
    assert resolve_pr_state(None, "feat", "o/r") == ("", None)


def test_teardown_dry_run_and_refusal(tmp_path, capsys):
    req = TeardownRequest(ref="r1", branch="feat")
    assert teardown(req, dry=True) == (True, [])
    out = capsys.readouterr().out
    assert "r1" in out and "branch=feat" in out
    refused = TeardownRequest(ref="r2", worktree_path=tmp_path, branch="feat")
    assert teardown(refused, dry=True) == (False, UNVERIFIED)
    forced = TeardownRequest(
        ref="r2", worktree_path=tmp_path, branch="feat", forced=True
    )
    assert teardown(forced, dry=True) == (False, UNVERIFIED)
    assert tmp_path.is_dir()


def test_teardown_request_defaults():
    r = TeardownRequest(ref="x")
    assert (r.name, r.worktree_path, r.branch, r.forced) == ("", None, None, False)
    assert r.delete_branch is False and r.is_mine is True


def test_close_unknown_query_exits_one(capsys):
    assert close_main(["no-such-worktree-zzq91"]) == 1
    assert "no configured worktree" in capsys.readouterr().err


def test_close_rejects_bad_option():
    with pytest.raises(SystemExit) as e:
        close_main(["--bogus-flag-zz"])
    assert e.value.code == 2
