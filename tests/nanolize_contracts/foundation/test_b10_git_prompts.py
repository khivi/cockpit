import pytest

from cockpit.lib.git import branch_exists, create_worktree, origin_base_resolves, require_git
from cockpit.lib.prompts import split_prompt_prefix


def test_create_worktree_creates_fresh_when_no_prefixed_branch(cockpit_repo):
    repo = cockpit_repo.repo
    wt_path = repo.parent / "freshfeat"
    branch = create_worktree(
        repo, "freshfeat", wt_path, base="main", branch_prefix="khivi/"
    )
    assert branch == "khivi/freshfeat"
    assert wt_path.exists()
    assert branch_exists(repo, "khivi/freshfeat") is True


def test_origin_base_resolves_normal_clone(cockpit_repo):
    assert origin_base_resolves(cockpit_repo.repo, "main") is True
    assert origin_base_resolves(cockpit_repo.repo, "no-such-base") is False


def test_require_git_returns_when_present():
    assert require_git() is None


def test_require_git_exits_when_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(SystemExit) as excinfo:
        require_git()
    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "git" in err
    assert "https://git-scm.com" in err


def test_split_no_prefix_body_only(cockpit_repo):
    assert split_prompt_prefix("do the task") == ("do the task", None)


def test_split_no_prefix_no_body(cockpit_repo):
    assert split_prompt_prefix(None) == (None, None)
