import os
import sys

import pytest

from cockpit.broadcast import main


def test_missing_message_is_usage_error(capsys):
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2
    assert "message" in capsys.readouterr().err


def test_repo_and_worktree_mutually_exclusive(capsys):
    with pytest.raises(SystemExit) as e:
        main(["hi", "--repo", "x", "--worktree", "/tmp"])
    assert e.value.code == 2
    assert "not allowed with" in capsys.readouterr().err


def test_unknown_option_rejected(capsys):
    with pytest.raises(SystemExit) as e:
        main(["hi", "--bogus"])
    assert e.value.code == 2


def test_help_exits_zero_and_lists_options(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    for opt in ("--dry", "--repo", "--worktree"):
        assert opt in out


def test_no_backend_binary_returns_one(tmp_path, capsys):
    old = os.environ.get("PATH")
    os.environ["PATH"] = str(tmp_path)
    try:
        rc = main(["/compact", "--dry"])
    finally:
        if old is None:
            del os.environ["PATH"]
        else:
            os.environ["PATH"] = old
    cap = capsys.readouterr()
    assert rc == 1
    assert cap.err.startswith("cockpit broadcast: workspace backend unavailable:")
    assert cap.out == ""
