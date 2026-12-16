import pytest

from cockpit.diff import main


def make_repo(path):
    git = path / ".git"
    (git / "objects").mkdir(parents=True)
    (git / "refs").mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    return path


def test_outside_a_git_repo_exits_2(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main([]) == 2
    cap = capsys.readouterr()
    assert "cockpit diff: not in a git repo" in cap.err
    assert cap.out == ""


@pytest.mark.parametrize("flag", ["--comments", "--ack"])
def test_comments_and_ack_outside_repo_exit_2(tmp_path, monkeypatch, capsys, flag):
    monkeypatch.chdir(tmp_path)
    assert main([flag]) == 2
    assert "not in a git repo" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["--comments", "--ack"],
        ["--branch", "--staged"],
        ["--unstaged", "--comments"],
        ["--last-turn", "--ack"],
        ["--bogus"],
    ],
)
def test_usage_errors_exit_2(argv, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 2
    assert "usage" in capsys.readouterr().err.lower()


def test_help_exits_0_and_lists_options(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for opt in ("--ack", "--base", "--comments", "--branch", "--staged"):
        assert opt in out


def test_comments_with_none_pending_is_repeatable(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_repo(tmp_path))
    for _ in range(2):
        assert main(["--comments"]) == 0
        out = capsys.readouterr().out
        assert out == "cockpit diff: no pending diff comments for this worktree\n"


def test_ack_with_nothing_pending_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(make_repo(tmp_path))
    for _ in range(2):
        assert main(["--ack"]) == 0
        assert capsys.readouterr().out == "cockpit diff: nothing to acknowledge\n"


def test_subdirectory_resolves_same_worktree(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    assert main(["--comments"]) == 0
    assert "no pending diff comments" in capsys.readouterr().out
