import pytest

from cockpit.spawn import main

PAIRS = [
    (["pos-branch", "--branch", "khivi/b"], "positional"),
    (["pos-branch", "--pr", "1"], "positional"),
    (["pos-branch", "--name", "x"], "positional"),
    (["pos-branch", "--skill", "x"], "positional"),
    (["--branch", "khivi/b", "--pr", "1"], "--branch"),
    (["--branch", "khivi/b", "--name", "x"], "--branch"),
    (["--branch", "khivi/b", "--skill", "x"], "--branch"),
    (["--pr", "1", "--name", "x"], "--pr"),
    (["--pr", "1", "--skill", "x"], "--pr"),
    (["--name", "x", "--skill", "y"], "--name"),
]


@pytest.mark.parametrize("argv,present", PAIRS)
def test_source_flags_strictly_mutex(argv, present, capsys):
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert "at most one" in err
    assert present in err


def test_cwd_cannot_combine(tmp_path, capsys):
    for argv in (["pos"], ["--branch", "khivi/x"], ["--pr", "1"]):
        assert main(argv + ["--cwd", str(tmp_path)]) == 1
        assert "--cwd" in capsys.readouterr().err


def test_cwd_missing_path(tmp_path, capsys):
    assert main(["--cwd", str(tmp_path / "gone")]) == 1
    assert "does not exist" in capsys.readouterr().err


def test_name_requires_repo_or_cwd(capsys):
    assert main(["--name", "foo"]) == 1
    err = capsys.readouterr().err
    assert "--repo" in err and "--cwd" in err


def test_review_with_skill_is_error(cockpit_repo, capsys):
    assert main(["--skill", "review", "--review", "--repo", "testrepo"]) == 1
    assert "--review" in capsys.readouterr().err


def test_review_with_bare_cwd_is_error(tmp_path, capsys):
    assert main(["--cwd", str(tmp_path), "--review"]) == 1
    assert "--review" in capsys.readouterr().err
