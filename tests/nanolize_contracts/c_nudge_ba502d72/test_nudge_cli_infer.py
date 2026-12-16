import os
import stat

import pytest

from cockpit.lib.nudge_cli import main


def make_fake_gh(tmp_path, body):
    d = tmp_path / "bin"
    d.mkdir()
    g = d / "gh"
    g.write_text("#!/bin/sh\n" + body + "\n")
    g.chmod(g.stat().st_mode | stat.S_IEXEC)
    return str(d)


@pytest.mark.parametrize("verb", ["mute", "unmute", "snooze", "wake", "status", "forget"])
def test_branch_without_pr_exits_2(verb, tmp_path, monkeypatch, capsys):
    d = make_fake_gh(tmp_path, "echo 'no pull requests found for branch x' >&2; exit 1")
    monkeypatch.setenv("PATH", d + os.pathsep + os.environ.get("PATH", ""))
    with pytest.raises(SystemExit) as e:
        main([verb])
    assert e.value.code == 2
    cap = capsys.readouterr()
    assert cap.err.startswith("the current branch has no PR, so there is nothing to " + verb)
    assert f"cockpit nudge {verb} 12345" in cap.err
    assert cap.out == ""


def test_gh_failure_exits_2_with_reason(tmp_path, monkeypatch, capsys):
    d = make_fake_gh(tmp_path, "echo 'auth broken' >&2; exit 1")
    monkeypatch.setenv("PATH", d + os.pathsep + os.environ.get("PATH", ""))
    with pytest.raises(SystemExit) as e:
        main(["status"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("could not ask gh for this branch's PR (auth broken)")
