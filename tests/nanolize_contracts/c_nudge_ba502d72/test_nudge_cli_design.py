import os
import tempfile

HOME_DIR = tempfile.mkdtemp(prefix="nudge-design-home-")
os.environ["COCKPIT_HOME"] = HOME_DIR

import pytest  # noqa: E402

from cockpit.lib.nudge_cli import main  # noqa: E402

GH = """#!/bin/sh
if [ "$1" = repo ]; then
  echo '{"owner":{"login":"acme"},"name":"widget","url":"https://github.com/acme/widget"}'
  exit 0
fi
if [ "$1" = pr ]; then
  if [ -n "$FAKE_NO_PR" ]; then echo 'no pull requests found for branch "x"' >&2; exit 1; fi
  echo 77
  exit 0
fi
exit 1
"""

GH_FAIL = """#!/bin/sh
echo 'HTTP 401: Bad credentials' >&2
exit 1
"""


def prepare(tmp_path, monkeypatch, script=GH):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(script)
    gh.chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.chdir(work)


def test_mute_status_list_unmute_forget_sequence(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["list"]) == 0
    assert capsys.readouterr().out == "no muted PRs\n"

    assert main(["mute", "9001", "--reason", "flaky ci"]) == 0
    out = capsys.readouterr().out
    assert out == "muted PR #9001 until forever\n  reason: flaky ci\n"

    assert main(["status", "9001"]) == 0
    assert (
        capsys.readouterr().out == "PR #9001: muted until forever\n  reason: flaky ci\n"
    )

    assert main(["list"]) == 0
    assert (
        capsys.readouterr().out
        == "acme_widget#9001  muted  until forever  — flaky ci\n"
    )

    assert main(["unmute", "9001"]) == 0
    assert capsys.readouterr().out == "unmuted PR #9001\n"
    assert main(["unmute", "9001"]) == 0
    assert capsys.readouterr().out == "PR #9001: not muted\n"
    assert main(["list"]) == 0
    assert capsys.readouterr().out == "no muted PRs\n"

    assert main(["forget", "9001"]) == 0
    assert capsys.readouterr().out == "deleted nudge file for PR #9001\n"
    assert main(["forget", "9001"]) == 0
    assert capsys.readouterr().out == "no nudge file for PR #9001\n"


def test_mute_with_until_prints_a_date(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["mute", "9002", "--until", "2h"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("muted PR #9002 until 20")
    assert "forever" not in out
    assert main(["forget", "9002"]) == 0
    capsys.readouterr()


def test_mute_bad_duration_returns_2(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["mute", "9003", "--until", "bogus"]) == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert cap.err.strip() != ""


def test_snooze_and_wake_sequence(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["snooze", "9004"]) == 0
    msg = "PR #9004 — wakes on a new comment, review, CI/conflict issue, or a push to a PR you're reviewing\n"
    assert capsys.readouterr().out == "snoozed " + msg
    assert main(["status", "9004"]) == 0
    assert (
        capsys.readouterr().out == "PR #9004: snoozed until a new comment or review\n"
    )
    assert main(["snooze", "9004"]) == 0
    assert capsys.readouterr().out == "re-snoozed " + msg
    assert main(["wake", "9004"]) == 0
    assert capsys.readouterr().out == "woke PR #9004\n"
    assert main(["wake", "9004"]) == 0
    assert capsys.readouterr().out == "PR #9004: already awake — re-stamped\n"
    assert main(["status", "9004"]) == 0
    assert capsys.readouterr().out == "PR #9004: not muted\n"
    assert main(["forget", "9004"]) == 0
    capsys.readouterr()


def test_snooze_clears_mute(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["mute", "9005", "--reason", "x"]) == 0
    assert main(["snooze", "9005"]) == 0
    capsys.readouterr()
    assert main(["list"]) == 0
    assert capsys.readouterr().out == "no muted PRs\n"
    assert main(["forget", "9005"]) == 0
    capsys.readouterr()


def test_pr_inferred_from_gh(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(["mute"]) == 0
    assert capsys.readouterr().out == "muted PR #77 until forever\n"
    assert main(["forget"]) == 0
    assert capsys.readouterr().out == "deleted nudge file for PR #77\n"


def test_no_pr_exits_2(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_NO_PR", "1")
    with pytest.raises(SystemExit) as e:
        main(["status"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "the current branch has no PR, so there is nothing to status" in err
    assert "cockpit nudge status 12345" in err


def test_gh_failure_exits_2(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch, GH_FAIL)
    with pytest.raises(SystemExit) as e:
        main(["status"])
    assert e.value.code == 2
    assert (
        "could not ask gh for this branch's PR (HTTP 401: Bad credentials)"
        in capsys.readouterr().err
    )


def test_unresolvable_repo_exits_2(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch, GH_FAIL)
    with pytest.raises(SystemExit) as e:
        main(["status", "5"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("could not resolve the repo for PR #5")
    assert "run this inside the repo's checkout" in err


def test_argparse_rejects(capsys):
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        main(["status", "abc"])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        main(["frobnicate"])
    assert e.value.code == 2
    capsys.readouterr()
