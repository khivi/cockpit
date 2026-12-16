import pytest

from cockpit.broadcast import main


def test_missing_message_exits_2(capsys):
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "message" in err
    assert "cockpit broadcast" in err


def test_repo_and_worktree_mutually_exclusive(capsys):
    with pytest.raises(SystemExit) as e:
        main(["/compact", "--repo", "a", "--worktree", "/tmp"])
    assert e.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_unknown_option_rejected(capsys):
    with pytest.raises(SystemExit) as e:
        main(["/compact", "--bogus"])
    assert e.value.code == 2
    assert "--bogus" in capsys.readouterr().err


def test_repo_requires_value(capsys):
    with pytest.raises(SystemExit) as e:
        main(["/compact", "--repo"])
    assert e.value.code == 2
    assert "--repo" in capsys.readouterr().err


def test_help_lists_options(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for opt in ("--dry", "--repo", "--worktree", "message"):
        assert opt in out
