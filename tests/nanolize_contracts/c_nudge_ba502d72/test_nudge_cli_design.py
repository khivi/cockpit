import pytest

from cockpit.lib.nudge_cli import main


def test_no_subcommand_exits_2(capsys):
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2
    assert "usage" in capsys.readouterr().err


def test_unknown_subcommand_exits_2():
    with pytest.raises(SystemExit) as e:
        main(["bogus"])
    assert e.value.code == 2


def test_non_integer_pr_exits_2(capsys):
    with pytest.raises(SystemExit) as e:
        main(["mute", "abc"])
    assert e.value.code == 2
    assert "invalid int value" in capsys.readouterr().err


def test_mute_bad_duration_returns_2(capsys):
    assert main(["mute", "7", "--until", "garbage"]) == 2
    cap = capsys.readouterr()
    assert cap.out == ""
    assert cap.err.strip() != ""


@pytest.mark.parametrize("verb", ["mute", "unmute", "snooze", "wake", "status", "forget"])
def test_outside_repo_exits_2_with_hint(verb, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as e:
        main([verb, "12345"])
    assert e.value.code == 2
    cap = capsys.readouterr()
    assert cap.err.startswith("could not resolve the repo for PR #12345")
    assert "run this inside the repo's checkout" in cap.err
    assert cap.out == ""
