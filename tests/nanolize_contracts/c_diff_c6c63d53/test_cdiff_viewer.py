from cockpit.diff import main


def make_repo(path):
    git = path / ".git"
    (git / "objects").mkdir(parents=True)
    (git / "refs").mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return path


def test_base_with_comments_is_accepted(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    assert main(["--comments", "--base", "dev"]) == 0
    assert capsys.readouterr().out == (
        "cockpit diff: no pending diff comments for this worktree\n"
    )


def test_base_option_requires_value(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    try:
        main(["--base"])
    except SystemExit as e:
        assert e.code == 2
    else:
        raise AssertionError("expected usage error")
