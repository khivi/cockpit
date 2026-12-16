import os
import stat
from pathlib import Path

import pytest

from cockpit.lib.gh import fetch_pr_state_for_branch, require_gh


def install_gh(tmp_path, monkeypatch, out="", rc=0):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    outfile = tmp_path / "out.txt"
    outfile.write_text(out, encoding="utf-8")
    argsfile = tmp_path / "args.txt"
    script = bindir / "gh"
    script.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$@\" > '{argsfile}'\n"
        f"cat '{outfile}'\n"
        f"exit {rc}\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + "/usr/bin" + os.pathsep + "/bin")
    return argsfile


def test_require_gh_exits_when_missing(tmp_path, monkeypatch, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(SystemExit) as excinfo:
        require_gh()
    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "gh" in err
    assert "https://cli.github.com" in err


def test_require_gh_returns_when_present(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch)
    assert require_gh() is None


def test_fetch_pr_state_for_branch_merged(tmp_path, monkeypatch):
    argsfile = install_gh(tmp_path, monkeypatch, out='[{"state": "MERGED", "number": 7}]')
    out = fetch_pr_state_for_branch("khivi/x", tmp_path)
    assert out == {"state": "MERGED", "number": 7}
    args = argsfile.read_text(encoding="utf-8").split("\n")
    assert args[:3] == ["pr", "list", "--head"] or args[:2] == ["pr", "list"]
    assert args[args.index("--state") + 1] == "all"
    assert args[args.index("--head") + 1] == "khivi/x"


def test_fetch_pr_state_for_branch_no_pr(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out="[]")
    assert fetch_pr_state_for_branch("khivi/x", tmp_path) is None


def test_fetch_pr_state_for_branch_gh_failure(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out="", rc=1)
    assert fetch_pr_state_for_branch("khivi/x", tmp_path) is None


def test_fetch_pr_state_for_branch_unparseable(tmp_path, monkeypatch):
    install_gh(tmp_path, monkeypatch, out="not json")
    assert fetch_pr_state_for_branch("khivi/x", tmp_path) is None
