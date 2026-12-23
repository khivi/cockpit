import pytest

from cockpit.diff import main


def make_repo(path):
    git = path / ".git"
    (git / "objects").mkdir(parents=True)
    (git / "refs").mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return path


def test_outside_git_repo_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main([]) == 2
    cap = capsys.readouterr()
    assert "cockpit diff: not in a git repo" in cap.err
    assert cap.out == ""


@pytest.mark.parametrize(
    "flags",
    [
        ["--branch", "--staged"],
        ["--comments", "--ack"],
        ["--ack", "--unstaged"],
        ["--comments", "--last-turn"],
    ],
)
def test_conflicting_flags_are_usage_errors(flags, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        main(flags)
    assert e.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_unknown_option_is_usage_error(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--bogus"])
    assert e.value.code == 2


def test_comments_with_none_pending_is_repeatable(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    for _ in range(2):
        assert main(["--comments"]) == 0
        assert capsys.readouterr().out == (
            "cockpit diff: no pending diff comments for this worktree\n"
        )


def test_ack_with_none_pending_says_so(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    assert main(["--ack"]) == 0
    assert capsys.readouterr().out == "cockpit diff: nothing to acknowledge\n"
    assert main(["--ack"]) == 0
    assert capsys.readouterr().out == "cockpit diff: nothing to acknowledge\n"


def test_comments_from_subdirectory_finds_worktree(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert main(["--comments"]) == 0
    assert "no pending diff comments" in capsys.readouterr().out
